// Reads the Wi-Fi networks Windows already heard. No retained pointers or shared state.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wlanapi.h>
#include <stdlib.h>
#include <string.h>

#define RECORD 52
typedef struct { UINT16 center, width; } Span;

static void put32(BYTE *p, UINT32 v) { p[0] = (BYTE)v; p[1] = (BYTE)(v >> 8); p[2] = (BYTE)(v >> 16); p[3] = (BYTE)(v >> 24); }
static UINT16 channel5(BYTE ch) { return (UINT16)(5000 + 5 * ch); }

// Always negative. Some WLAN calls return an HRESULT, whose top bit would flip the sign.
static INT32 failure(DWORD err) {
    if ((err & 0xffff0000) == 0x80070000) err &= 0xffff;
    err &= 0x7fffffff;
    return -(INT32)(err ? err : ERROR_GEN_FAILURE);
}

// The channel a network occupies, from its HT, VHT and HE operation elements.
static Span span(UINT32 mhz, const BYTE *ie, size_t n) {
    Span ht = {(UINT16)mhz, 20}, wide = {0, 0};
    for (size_t i = 0; i + 2 <= n;) {
        BYTE id = ie[i], len = ie[i + 1];
        const BYTE *d = ie + i + 2;
        if (i + 2 + len > n) break;
        i += 2 + (size_t)len;
        if (id == 61 && len >= 2 && (d[1] & 4)) {
            if ((d[1] & 3) == 1) ht = (Span){(UINT16)(mhz + 10), 40};
            if ((d[1] & 3) == 3) ht = (Span){(UINT16)(mhz - 10), 40};
        }
        if (id == 192 && len >= 3 && d[0]) {
            int gap = d[2] ? abs((int)d[2] - (int)d[1]) : 0;
            if (d[0] == 1 && gap == 8) wide = (Span){channel5(d[2]), 160};
            else wide = (Span){channel5(d[1]), (UINT16)(d[0] == 2 ? 160 : 80)};
        }
        if (id == 255 && len >= 7 && d[0] == 36 && mhz >= 5945) {
            // HE operation: skip the optional VHT (3) and co-hosted BSS (1) fields.
            size_t at = 7 + ((d[2] & 0x40) ? 3 : 0) + ((d[2] & 0x80) ? 1 : 0);
            if ((d[3] & 2) && at + 5 <= len) {
                BYTE mode = d[at + 1] & 3, seg = mode == 3 && d[at + 3] ? d[at + 3] : d[at + 2];
                wide = (Span){(UINT16)(5950 + 5 * seg), (UINT16)(20 << mode)};
            }
        }
    }
    return wide.width ? wide : ht;
}

// Writes one 52-byte record per network: seen (unix s), MHz, center, width, dBm, MAC, SSID.
// Returns the bytes written or a negative Windows error. scan != 0 only asks for a new sweep.
INT32 pc_wlan(BYTE *out, size_t cap, INT32 scan) {
    HANDLE h = NULL;
    DWORD version = 0;
    DWORD err = WlanOpenHandle(2, NULL, &version, &h);
    if (err) return failure(err);
    PWLAN_INTERFACE_INFO_LIST cards = NULL;
    size_t used = 0;
    err = WlanEnumInterfaces(h, NULL, &cards);
    if (!err && !cards->dwNumberOfItems) err = ERROR_NOT_FOUND;
    for (DWORD c = 0; !err && c < cards->dwNumberOfItems; ++c) {
        const GUID *card = &cards->InterfaceInfo[c].InterfaceGuid;
        if (scan) { err = WlanScan(h, card, NULL, NULL, NULL); continue; }
        PWLAN_BSS_LIST list = NULL;
        err = WlanGetNetworkBssList(h, card, NULL, dot11_BSS_type_any, FALSE, NULL, &list);
        if (err) break;
        for (DWORD i = 0; i < list->dwNumberOfItems && used + RECORD <= cap; ++i) {
            const WLAN_BSS_ENTRY *b = &list->wlanBssEntries[i];
            UINT32 mhz = b->ulChCenterFrequency / 1000;
            Span s = span(mhz, (const BYTE *)b + b->ulIeOffset, b->ulIeSize);
            BYTE *p = out + used;
            memset(p, 0, RECORD);
            put32(p, (UINT32)(b->ullHostTimestamp / 10000000ULL - 11644473600ULL));
            put32(p + 4, mhz | (UINT32)s.center << 16);
            p[8] = (BYTE)s.width;
            p[9] = (BYTE)(b->lRssi < -128 ? -128 : b->lRssi > -1 ? -1 : b->lRssi);
            memcpy(p + 10, b->dot11Bssid, 6);
            p[16] = (BYTE)min(b->dot11Ssid.uSSIDLength, 32);
            memcpy(p + 17, b->dot11Ssid.ucSSID, p[16]);
            used += RECORD;
        }
        WlanFreeMemory(list);
    }
    if (cards) WlanFreeMemory(cards);
    WlanCloseHandle(h, NULL);
    return err ? failure(err) : (INT32)used;
}
