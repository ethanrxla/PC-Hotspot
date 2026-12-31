// Single-owner WinDivert 2.2 x64 ABI bridge. Keep the two overlapped
// operations in native storage: Windows may write after a Blood borrow ends.
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <windows.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <wchar.h>

typedef struct {
    INT64 timestamp;
    UINT8 layer, event, flags, reserved;
    UINT32 padding, index, subindex;
    UINT8 tail[56];
} Address;
_Static_assert(sizeof(Address) == 80 && sizeof(void *) == 8, "WinDivert 2.2 x64");

static HANDLE (*open_filter)(const char *, int, INT16, UINT64);
static BOOL (*receive)(HANDLE, void *, UINT, UINT *, UINT64, Address *, UINT *, OVERLAPPED *);
static BOOL (*inject)(HANDLE, const void *, UINT, UINT *, UINT64, const Address *, UINT, OVERLAPPED *);
static BOOL (*checksums)(void *, UINT, Address *, UINT64);
static BOOL (*compile)(const char *, int, char *, UINT, const char **, UINT *);
static BOOL (*close_filter)(HANDLE);

typedef struct {
    HANDLE handle;
    OVERLAPPED io;
    UINT addr_len;
    Address address[32];
    BYTE packet[262144];
    BOOL pending;
} Slot;

static Slot slot[2];
static Address last;
static HANDLE events[2];
static unsigned next;
static BOOL wg_active;
DWORD pc_open(BOOL dry, const char *network, const char *forward) {
    const char *filters[] = {network, forward};
    HMODULE dll = LoadLibraryExW(L"WinDivert.dll", NULL,
        LOAD_LIBRARY_SEARCH_APPLICATION_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32);
    if (!dll) return GetLastError();
#define LOAD(var, symbol) do { \
    var = (void *)GetProcAddress(dll, "WinDivert" #symbol); \
    if (!var) return ERROR_PROC_NOT_FOUND; \
} while (0)
    LOAD(open_filter, Open);
    LOAD(receive, RecvEx);
    LOAD(inject, SendEx);
    LOAD(checksums, HelperCalcChecksums);
    LOAD(close_filter, Close);
    LOAD(compile, HelperCompileFilter);
    for (int i = 0; i < 2; ++i) {
        if (!compile(filters[i], i, NULL, 0, NULL, NULL)) return ERROR_INVALID_DATA;
        if (dry == 1) continue;
        slot[i].handle = open_filter(dry == 2 ? "false" : filters[i], i, 100, 0);
        if (slot[i].handle == INVALID_HANDLE_VALUE) return GetLastError();
        events[i] = CreateEventW(NULL, TRUE, FALSE, NULL);
        if (!events[i]) return GetLastError();
    }
    return 0;
}

// Windows' sharing driver forwards its own copy of every client packet, even
// one this engine captured. On a tunnelled device that copy races the tunnel:
// it exposes the home address and resets the device's connections. Block it
// just above that driver, except for local and Tailscale destinations, which
// leave directly. The session is dynamic, so the filters die with the engine.
#include <initguid.h>
#include <fwpmu.h>
DEFINE_GUID(guard_layer, 0xa82acc24, 0x4ee1, 0x4ee1, 0xb4, 0x65, 0xfd, 0x1d, 0x25, 0xcb, 0x10, 0xa4);
DEFINE_GUID(guard_src, 0xae96897e, 0x2e94, 0x4bc9, 0xb3, 0x13, 0xb2, 0x7e, 0xe8, 0x0e, 0x57, 0x4d);
DEFINE_GUID(guard_dst, 0x2d79133b, 0xb390, 0x45c6, 0x86, 0x99, 0xac, 0xac, 0xea, 0xaf, 0xed, 0x33);
DEFINE_GUID(guard_sublayer, 0xeebecc03, 0xced4, 0x4380, 0x81, 0x9a, 0x27, 0x34, 0x39, 0x7b, 0x2b, 0x74);
#define GUARD_CLIENTS 254
#define GUARD_EXEMPT 1024
static HANDLE guard;
static UINT64 guard_id[GUARD_CLIENTS];
static UINT guard_count;
static BYTE guard_seen[4 * (GUARD_CLIENTS + GUARD_EXEMPT)];
static size_t guard_n, guard_m;

static UINT32 be32(const BYTE *p) { return (UINT32)p[0] << 24 | p[1] << 16 | p[2] << 8 | p[3]; }
static int by_low(const void *a, const void *b) {
    UINT32 x = ((const FWP_RANGE0 *)a)->valueLow.uint32, y = ((const FWP_RANGE0 *)b)->valueLow.uint32;
    return (x > y) - (x < y);
}

// Destinations to block: every address outside the sorted exemptions.
static UINT guard_gaps(const BYTE *exempt, size_t m, FWP_RANGE0 *gap) {
    static const UINT32 fixed[][2] = {
        {0x0A000000, 0x0AFFFFFF}, {0x64400000, 0x647FFFFF}, {0xAC100000, 0xAC1FFFFF},
        {0xC0A80000, 0xC0A8FFFF}, {0xC0C80000, 0xC0C800FF}, {0xE0000000, 0xFFFFFFFF}};
    static FWP_RANGE0 skip[GUARD_EXEMPT + 6];
    UINT k = 0, n = 0;
    for (; k < 6; ++k) { skip[k].valueLow.uint32 = fixed[k][0]; skip[k].valueHigh.uint32 = fixed[k][1]; }
    for (size_t i = 0; i < m; i += 4, ++k) skip[k].valueLow.uint32 = skip[k].valueHigh.uint32 = be32(exempt + i);
    qsort(skip, k, sizeof(*skip), by_low);
    UINT64 at = 0;
    for (UINT i = 0; i < k; ++i) {
        if (skip[i].valueLow.uint32 > at) {
            gap[n].valueLow.type = gap[n].valueHigh.type = FWP_UINT32;
            gap[n].valueLow.uint32 = (UINT32)at;
            gap[n++].valueHigh.uint32 = skip[i].valueLow.uint32 - 1;
        }
        if ((UINT64)skip[i].valueHigh.uint32 + 1 > at) at = (UINT64)skip[i].valueHigh.uint32 + 1;
    }
    return n;
}

// Both lists are packed big-endian IPv4 addresses. Returns a Win32 error.
DWORD pc_guard(const BYTE *clients, size_t n, const BYTE *exempt, size_t m) {
    if (n % 4 || m % 4 || n > 4 * GUARD_CLIENTS || m > 4 * GUARD_EXEMPT) return ERROR_INVALID_PARAMETER;
    if (n == guard_n && m == guard_m && !memcmp(guard_seen, clients, n) && !memcmp(guard_seen + n, exempt, m)) return 0;
    DWORD e;
    if (!guard) {
        FWPM_SESSION0 session = {.flags = FWPM_SESSION_FLAG_DYNAMIC};
        if ((e = FwpmEngineOpen0(NULL, RPC_C_AUTHN_WINNT, NULL, &session, &guard))) { guard = NULL; return e; }
    }
    static FWP_RANGE0 gap[GUARD_EXEMPT + 7];
    static FWPM_FILTER_CONDITION0 c[GUARD_EXEMPT + 8];
    UINT64 id[GUARD_CLIENTS], weight = 0xFFFFFFFFFFFFFFFEULL;
    UINT gaps = guard_gaps(exempt, m, gap);
    c[0] = (FWPM_FILTER_CONDITION0){.fieldKey = guard_src, .matchType = FWP_MATCH_EQUAL, .conditionValue.type = FWP_UINT32};
    // Conditions on the same field are alternatives.
    for (UINT i = 0; i < gaps; ++i) {
        c[i + 1] = (FWPM_FILTER_CONDITION0){.fieldKey = guard_dst, .matchType = FWP_MATCH_RANGE, .conditionValue.type = FWP_RANGE_TYPE};
        c[i + 1].conditionValue.rangeValue = &gap[i];
    }
    if ((e = FwpmTransactionBegin0(guard, 0))) return e;
    for (UINT i = 0; !e && i < guard_count; ++i) e = FwpmFilterDeleteById0(guard, guard_id[i]);
    for (UINT i = 0; !e && i < n / 4; ++i) {
        c[0].conditionValue.uint32 = be32(clients + 4 * i);
        FWPM_FILTER0 f = {.displayData.name = L"PC-Hotspot tunnel leak guard", .layerKey = guard_layer,
            .subLayerKey = guard_sublayer, .action.type = FWP_ACTION_BLOCK, .numFilterConditions = gaps + 1, .filterCondition = c};
        f.weight.type = FWP_UINT64;
        f.weight.uint64 = &weight;
        e = FwpmFilterAdd0(guard, &f, NULL, &id[i]);
    }
    if (!e) e = FwpmTransactionCommit0(guard);
    if (e) { FwpmTransactionAbort0(guard); return e; }
    memcpy(guard_id, id, sizeof(*id) * (guard_count = (UINT)(n / 4)));
    memcpy(guard_seen, clients, guard_n = n);
    memcpy(guard_seen + n, exempt, guard_m = m);
    return 0;
}

// FIREWALL
#include <ws2tcpip.h>

UINT64 pc_local_day(void) {
    SYSTEMTIME t;
    GetLocalTime(&t);
    return (UINT64)t.wYear * 10000 + t.wMonth * 100 + t.wDay;
}

// IPFORWARD exposes source and destination, but neither protocol nor port.
// A private sublayer keeps soft permits from overriding the tunnel guard.
// All replacement filters commit together. Closing the dynamic session
// releases both the filters and the sublayer.
DEFINE_GUID(fire_layer6, 0x7b964818, 0x19c7, 0x493a, 0xb7, 0x1f, 0x83, 0x2c, 0x36, 0x84, 0xd2, 0x8c);
DEFINE_GUID(fire_sub, 0xa081c5dd, 0xf761, 0x422c, 0x8b, 0x69, 0x76, 0x36, 0xc4, 0x4b, 0xdf, 0x89);
#define FIRE_MAX 32768
static HANDLE fire;
static UINT64 fire_ids[FIRE_MAX], pending_ids[FIRE_MAX];
static size_t fire_count, fire_size;
static char fire_saved[4194304], fire_text[4194305];

static DWORD fire_add(char *line, size_t i) {
    char *op = strchr(line, ' ');
    if (!op || i >= FIRE_MAX) return ERROR_INVALID_DATA;
    *op++ = 0;
    int v6 = strchr(line, ':') != NULL;
    int af = v6 ? AF_INET6 : AF_INET;
    FWP_BYTE_ARRAY16 src = {0}, dst = {0};
    FWP_V4_ADDR_AND_MASK a4 = {0};
    FWP_V6_ADDR_AND_MASK a6 = {0};
    if (InetPtonA(af, line, src.byteArray16) != 1) return ERROR_INVALID_DATA;
    FWPM_FILTER_CONDITION0 c[2] = {
        {.fieldKey = guard_src, .matchType = FWP_MATCH_EQUAL},
        {.fieldKey = guard_dst, .matchType = FWP_MATCH_EQUAL}
    };
    if (v6) {
        c[0].conditionValue.type = FWP_BYTE_ARRAY16_TYPE;
        c[0].conditionValue.byteArray16 = &src;
    } else {
        c[0].conditionValue.type = FWP_UINT32;
        c[0].conditionValue.uint32 = be32(src.byteArray16);
    }
    if (*op != '!') {
        if (*op != '+' && *op != '-') return ERROR_INVALID_DATA;
        char *ip = op + 1, *slash = strchr(ip, '/');
        unsigned bits = v6 ? 128 : 32;
        if (slash) {
            *slash++ = 0;
            char *end;
            unsigned long value = strtoul(slash, &end, 10);
            if (end == slash || *end || value > bits) return ERROR_INVALID_DATA;
            bits = value;
        }
        if (InetPtonA(af, ip, dst.byteArray16) != 1) return ERROR_INVALID_DATA;
        if (v6) {
            for (unsigned j = 0; j < bits; j++)
                a6.addr[j/8] |= dst.byteArray16[j/8] & (128u >> (j%8));
            a6.prefixLength = (UINT8)bits;
            c[1].conditionValue.type = FWP_V6_ADDR_MASK;
            c[1].conditionValue.v6AddrMask = &a6;
        } else {
            a4.mask = bits ? UINT32_MAX << (32 - bits) : 0;
            a4.addr = be32(dst.byteArray16) & a4.mask;
            c[1].conditionValue.type = FWP_V4_ADDR_MASK;
            c[1].conditionValue.v4AddrMask = &a4;
        }
    }
    UINT64 weight = FIRE_MAX - i;
    FWPM_FILTER0 f = {.displayData.name = L"PC-Hotspot device firewall",
        .layerKey = v6 ? fire_layer6 : guard_layer, .subLayerKey = fire_sub,
        .action.type = *op == '+' ? FWP_ACTION_PERMIT : FWP_ACTION_BLOCK,
        .numFilterConditions = *op == '!' ? 1 : 2, .filterCondition = c};
    f.weight.type = FWP_UINT64;
    f.weight.uint64 = &weight;
    return FwpmFilterAdd0(fire, &f, NULL, &pending_ids[i]);
}

DWORD pc_firewall(const BYTE *data, size_t n) {
    if (n > sizeof fire_saved) return ERROR_BUFFER_OVERFLOW;
    if (n == fire_size && (!n || !memcmp(data, fire_saved, n))) return 0;
    DWORD err;
    if (!fire) {
        FWPM_SESSION0 s = {.flags = FWPM_SESSION_FLAG_DYNAMIC};
        if ((err = FwpmEngineOpen0(NULL, RPC_C_AUTHN_WINNT, NULL, &s, &fire))) { fire = NULL; return err; }
        FWPM_SUBLAYER0 sub = {.subLayerKey = fire_sub, .displayData.name = L"PC-Hotspot device rules", .weight = 0xfffe};
        if ((err = FwpmSubLayerAdd0(fire, &sub, NULL))) {
            FwpmEngineClose0(fire); fire = NULL; return err;
        }
    }
    if (n) memcpy(fire_text, data, n);
    fire_text[n] = 0;
    if ((err = FwpmTransactionBegin0(fire, 0))) return err;
    for (size_t i = 0; !err && i < fire_count; i++) err = FwpmFilterDeleteById0(fire, fire_ids[i]);
    size_t count = 0;
    for (char *p = fire_text; !err && p < fire_text + n;) {
        char *next = strchr(p, '\n');
        if (!next) { err = ERROR_INVALID_DATA; break; }
        *next = 0;
        err = fire_add(p, count++);
        p = next + 1;
    }
    if (!err) err = FwpmTransactionCommit0(fire);
    if (err) { FwpmTransactionAbort0(fire); return err; }
    memcpy(fire_ids, pending_ids, count * sizeof *fire_ids);
    if (n) memcpy(fire_saved, data, n);
    fire_size = n;
    fire_count = count;
    return 0;
}

void pc_close(void) {
    if (fire) { FwpmEngineClose0(fire); fire = NULL; fire_count = fire_size = 0; }
    if (guard) { FwpmEngineClose0(guard); guard = NULL; guard_count = 0; guard_n = guard_m = 0; }
    for (int i = 0; i < 2; ++i) {
        Slot *s = &slot[i];
        if (s->handle && s->handle != INVALID_HANDLE_VALUE) {
            if (s->pending) {
                DWORD ignored;
                CancelIoEx(s->handle, &s->io);
                GetOverlappedResult(s->handle, &s->io, &ignored, TRUE);
            }
            close_filter(s->handle);
        }
        if (events[i]) CloseHandle(events[i]);
    }
}

static BOOL drain(BYTE *out, size_t cap, UINT32 *index, UINT32 *layer);
static Slot *batch;
static UINT cursor, offset, total;
static BOOL flush(void);
// Poll so the watchdog can distinguish an idle network from a stalled loop.
static DWORD poll_ms = 100;
int pc_recv(BYTE *out, size_t cap, UINT32 *index, UINT32 *layer) {
    if (batch) return drain(out, cap, index, layer);
    if (!flush()) return -1;
    for (int i = 0; i < 2; ++i) {
        Slot *s = &slot[i];
        if (s->pending) continue;
        s->io = (OVERLAPPED){.hEvent = events[i]};
        ResetEvent(events[i]);
        s->addr_len = sizeof(s->address);
        if (!receive(s->handle, s->packet, sizeof(s->packet), NULL, 0,
                     s->address, &s->addr_len, &s->io) && GetLastError() != ERROR_IO_PENDING)
            return -1;
        s->pending = TRUE;
    }
    HANDLE pair[] = {events[next], events[next ^ 1]};
    DWORD wait = wg_active && poll_ms > 2 ? 2 : poll_ms;
    DWORD result = WaitForMultipleObjects(2, pair, FALSE, wait);
    if (result == WAIT_TIMEOUT) return 0;
    if (result > WAIT_OBJECT_0 + 1) return -1;
    unsigned i = next ^ (result - WAIT_OBJECT_0);
    next = i ^ 1;
    Slot *s = &slot[i];
    DWORD n;
    s->pending = FALSE;
    if (!GetOverlappedResult(s->handle, &s->io, &n, FALSE) || n > sizeof(s->packet) ||
        !s->addr_len || s->addr_len > sizeof(s->address) || s->addr_len % sizeof(Address)) return -1;
    batch = s;
    total = n;
    offset = cursor = 0;
    return drain(out, cap, index, layer);
}

static int drain(BYTE *out, size_t cap, UINT32 *index, UINT32 *layer) {
    BYTE *p = batch->packet + offset;
    if (total - offset < 20) return -1;
    UINT n = (p[0] >> 4) == 6 ? 40 + p[4]*256 + p[5] : p[2]*256 + p[3];
    if (n < 20 || n > cap || n > total - offset) return -1;
    last = batch->address[cursor++];
    *index = last.index;
    *layer = last.layer;
    memcpy(out, p, n);
    offset += n;
    if (cursor * sizeof(Address) == batch->addr_len) {
        if (offset != total) return -1;
        batch = NULL;
    }
    return (int)n;
}

static Address dest[32];
static BYTE bytes[262144];
static UINT count, used;

static BOOL flush(void) {
    if (!count) return TRUE;
    UINT sent = 0;
    BOOL ok = inject(slot[dest[0].layer].handle, bytes, used, &sent, 0,
                     dest, count * sizeof(Address), NULL) && sent == used;
    used = count = 0;
    return ok;
}

// reply: 0 resend as captured, 1 answer the sender, 2 resend after an edit.
BOOL pc_send(BYTE *packet, size_t len, int reply) {
    if (!len || len > 65575 || last.layer > 1) return FALSE;
    Address a = last;
    if (reply) {
        if (reply == 1) {
            a.layer = 0;
            a.flags = 2 | ((packet[0] >> 4) == 6 ? 16 : 0);
        }
        if (!checksums(packet, (UINT)len, &a, 0)) return FALSE;
    }
    if (count && (dest[0].layer != a.layer || count == 32 || used + len > sizeof(bytes)))
        if (!flush()) return FALSE;
    memcpy(bytes + used, packet, len);
    used += (UINT)len;
    dest[count++] = a;
    return TRUE;
}

#include <psapi.h>
UINT64 pc_rss(void) {
    PROCESS_MEMORY_COUNTERS info;
    return GetProcessMemoryInfo(GetCurrentProcess(), &info, sizeof(info)) ? info.WorkingSetSize : 0;
}
DWORD pc_pid(void) { return GetCurrentProcessId(); }

void pc_retry_delay(void) { Sleep(500); }
static HANDLE monitor;
BOOL pc_watch(void) {
    if (monitor) return WaitForSingleObject(monitor, 0) == WAIT_TIMEOUT;
    wchar_t exe[MAX_PATH], cmd[2*MAX_PATH];
    UINT n = GetSystemDirectoryW(exe, MAX_PATH);
    if (!n || n >= MAX_PATH - 48) return FALSE;
    wcscat(exe, L"\\WindowsPowerShell\\v1.0\\powershell.exe");
    swprintf(cmd, 2*MAX_PATH, L"\"%ls\" -NoProfile -NonInteractive -ExecutionPolicy Bypass -File scripts\\watchdog.ps1 -EnginePid %lu -Network %llu -Forward %llu", exe, pc_pid(),
             (UINT64)slot[0].handle, (UINT64)slot[1].handle);
    PROCESS_INFORMATION pi;
    STARTUPINFOW si = {.cb = sizeof(si)};
    if (!CreateProcessW(exe, cmd, NULL, NULL, FALSE, CREATE_NO_WINDOW, NULL, NULL, &si, &pi)) return FALSE;
    CloseHandle(pi.hThread);
    monitor = pi.hProcess;
    return TRUE;
}

void pc_tor_poll(BOOL active) { poll_ms = active ? 5 : 100; }
// Queued replies can be generated long after the capture batch was drained.
BOOL pc_queued_reply(BYTE *packet, size_t len, UINT32 index) {
    Address saved = last;
    last = (Address){.index=index, .flags=(len && packet[0] >> 4 == 6) ? 16 : 0};
    BOOL ok = pc_send(packet,len,TRUE);
    last = saved;
    return ok;
}

/* Optional in-process BoringTun binding. Called only on the capture thread. */
static UINT32 (*configure_peer)(UINT64 *, const BYTE *, size_t, BYTE *, size_t);
static UINT32 (*transfer)(UINT64, BYTE *, size_t, int);
UINT32 pc_wg_config(UINT64 *slot, const BYTE *data, size_t n, BYTE *info, size_t cap) {
    if (!configure_peer) {
        HMODULE dll = LoadLibraryExW(L"hotspot_wg.dll", NULL,
            LOAD_LIBRARY_SEARCH_APPLICATION_DIR | LOAD_LIBRARY_SEARCH_SYSTEM32);
        if (!dll) return 6;
        transfer = (void *)GetProcAddress(dll, "wg_packet");
        configure_peer = (void *)GetProcAddress(dll, "wg_config");
        if (!configure_peer || !transfer) { configure_peer = NULL; FreeLibrary(dll); return 6; }
    }
    UINT32 result = configure_peer(slot, data, n, info, cap);
    wg_active |= *slot != 0;
    return result;
}
UINT32 pc_wg_packet(UINT64 slot, BYTE *data, size_t len, int send) {
    if (!transfer || !slot) return 0;
    if (send && !checksums(data, (UINT)len, NULL, 0)) return 0;
    return transfer(slot, data, len, send);
}
