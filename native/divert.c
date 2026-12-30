// Single-owner WinDivert 2.2 x64 ABI bridge. Keep the two overlapped
// operations in native storage: Windows may write after a Blood borrow ends.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdint.h>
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

void pc_close(void) {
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
