// Windows lifetime and nonblocking loopback I/O only. No driver or adapter.
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <windows.h>
#include <stdint.h>
#include <wchar.h>

static HANDLE job, child, logs;
static SRWLOCK lock = SRWLOCK_INIT;
static LONG progress = -1;

int pc_tor_status(void) {
    AcquireSRWLockShared(&lock);
    int n = child && WaitForSingleObject(child, 0) != WAIT_TIMEOUT ? -2 : progress;
    ReleaseSRWLockShared(&lock);
    return n;
}

void pc_tor_stop(void) {
    AcquireSRWLockExclusive(&lock);
    if (job) CloseHandle(job);
    if (child) CloseHandle(child);
    if (logs) CloseHandle(logs);
    job = child = logs = NULL;
    progress = -2;
    ReleaseSRWLockExclusive(&lock);
}

// Attach at creation, including if the parent dies during startup. Inherit
// only the log writer and NUL, never engine sockets or driver handles.
int pc_tor_start(const char *root, unsigned short socks, unsigned short dns) {
    wchar_t exe[MAX_PATH], data[MAX_PATH], cmd[2048];
    DWORD n = GetModuleFileNameW(NULL, exe, MAX_PATH);
    if (!n || n >= MAX_PATH-16 || !wcsrchr(exe,L'\\') ||
        !MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, root,-1,data,MAX_PATH)) return -2;
    wcscpy_s(wcsrchr(exe,L'\\'), MAX_PATH - (wcsrchr(exe,L'\\') - exe), L"\\tor\\tor.exe");
    if (GetFileAttributesW(exe)==INVALID_FILE_ATTRIBUTES) {
        AcquireSRWLockExclusive(&lock);
        progress = -1;
        ReleaseSRWLockExclusive(&lock);
        return -1;
    }
    swprintf(cmd,2048,L"\"%ls\" -f \"%ls\\tor\\empty.torrc\" --ignore-missing-torrc "
        L"--DataDirectory \"%ls\\tor\" --SocksPort \"127.0.0.1:%u IsolateSOCKSAuth\" "
        L"--DNSPort 127.0.0.1:%u --Log \"notice stdout\" --ClientOnly 1",
        exe,data,data,socks,dns);
    SECURITY_ATTRIBUTES sa = {sizeof(sa), NULL, TRUE};
    HANDLE reader=NULL, inherit[2]={NULL,NULL}, j=CreateJobObjectW(NULL,NULL);
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits={0};
    limits.BasicLimitInformation.LimitFlags=JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE;
    STARTUPINFOEXW si={0};
    si.StartupInfo.cb=sizeof(si);
    PROCESS_INFORMATION pi={0};
    SIZE_T size=0;
    InitializeProcThreadAttributeList(NULL,2,0,&size);
    si.lpAttributeList=HeapAlloc(GetProcessHeap(),0,size);
    BOOL init=si.lpAttributeList && InitializeProcThreadAttributeList(si.lpAttributeList,2,0,&size);
    if (!init || !j || !SetInformationJobObject(j,JobObjectExtendedLimitInformation,&limits,sizeof(limits)) ||
        !CreatePipe(&reader,&inherit[0],&sa,0)) goto end;
    inherit[1]=CreateFileW(L"NUL",GENERIC_READ,FILE_SHARE_READ|FILE_SHARE_WRITE,&sa,OPEN_EXISTING,0,NULL);
    if (inherit[1]==INVALID_HANDLE_VALUE ||
        !UpdateProcThreadAttribute(si.lpAttributeList,0,PROC_THREAD_ATTRIBUTE_HANDLE_LIST,inherit,sizeof(inherit),NULL,NULL) ||
        !UpdateProcThreadAttribute(si.lpAttributeList,0,PROC_THREAD_ATTRIBUTE_JOB_LIST,&j,sizeof(j),NULL,NULL)) goto end;
    si.StartupInfo.dwFlags=STARTF_USESTDHANDLES;
    si.StartupInfo.hStdInput=inherit[1];
    si.StartupInfo.hStdOutput=si.StartupInfo.hStdError=inherit[0];
    if (CreateProcessW(exe,cmd,NULL,NULL,TRUE,CREATE_NO_WINDOW|EXTENDED_STARTUPINFO_PRESENT,
                       NULL,NULL,&si.StartupInfo,&pi)) {
        CloseHandle(pi.hThread);
        AcquireSRWLockExclusive(&lock);
        job=j; logs=reader; child=pi.hProcess; progress=0;
        ReleaseSRWLockExclusive(&lock);
    }
end:
    if (init) DeleteProcThreadAttributeList(si.lpAttributeList);
    if (si.lpAttributeList) HeapFree(GetProcessHeap(),0,si.lpAttributeList);
    for (int i=0;i<2;i++) if (inherit[i] && inherit[i]!=INVALID_HANDLE_VALUE) CloseHandle(inherit[i]);
    if (!pi.hProcess) {
        if (reader) CloseHandle(reader);
        if (j) CloseHandle(j);
        return -2;
    }
    return 0;
}

int pc_tor_read(unsigned char *buf,size_t len,int pct) {
    DWORD n=0;
    AcquireSRWLockExclusive(&lock);
    progress=pct;
    ReleaseSRWLockExclusive(&lock);
    if (pc_tor_status()<0 || !PeekNamedPipe(logs,NULL,0,NULL,&n,NULL)) return -1;
    if (n && !ReadFile(logs,buf,(DWORD)min(n,len),&n,NULL)) return -1;
    return (int)n;
}

uint64_t pc_tor_socket(unsigned short port) {
    // The capture thread owns all Tor sockets. Do not depend on another
    // runtime service having initialized Winsock.
    static BOOL started;
    if (!started) {
        WSADATA data;
        if (WSAStartup(MAKEWORD(2,2), &data)) return 0;
        started=TRUE;
    }
    if (pc_tor_status()!=100) return 0;
    SOCKET s=socket(AF_INET,SOCK_STREAM,IPPROTO_TCP);
    if (s==INVALID_SOCKET) return 0;
    u_long on=1;
    struct sockaddr_in a={0};
    a.sin_family=AF_INET; a.sin_addr.s_addr=htonl(INADDR_LOOPBACK); a.sin_port=htons(port);
    if (ioctlsocket(s,FIONBIO,&on) ||
        (connect(s,(struct sockaddr *)&a,sizeof(a)) && WSAGetLastError()!=WSAEWOULDBLOCK)) {
        closesocket(s); return 0;
    }
    return s;
}
int pc_tor_write(SOCKET s,const char *p,size_t n) {
    if (!n) return shutdown(s,SD_SEND)==0 ? 1 : -1;
    int r=send(s,p,(int)n,0);
    int e=WSAGetLastError();
    return r<0 && (e==WSAEWOULDBLOCK || e==WSAENOTCONN) ? 0 : r;
}
int pc_tor_recv(SOCKET s,char *p,size_t n) {
    int r=recv(s,p,(int)n,0);
    if (r==0) return -2;
    return r<0 && WSAGetLastError()==WSAEWOULDBLOCK ? 0 : r;
}
void pc_tor_close(SOCKET s) { if (s) closesocket(s); }
