#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <wincrypt.h>
#include <dpapi.h>

// No retained pointers or shared state. The SYSTEM watchdog reads this blob.
UINT32 pc_protect(const BYTE *data, size_t n, BYTE *dst, size_t cap) {
    if (!n || n > 1024) return 0;
    DATA_BLOB input = {(DWORD)n, (BYTE *)data}, output = {0};
    if (!CryptProtectData(&input, NULL, NULL, NULL, NULL,
                          CRYPTPROTECT_LOCAL_MACHINE | CRYPTPROTECT_UI_FORBIDDEN, &output)) return 0;
    DWORD size = output.cbData <= cap ? output.cbData : 0;
    if (size) CopyMemory(dst, output.pbData, size);
    LocalFree(output.pbData);
    return size;
}
