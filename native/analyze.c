// One in-memory job. Only the HTTP thread touches WinHTTP. Blood polls without
// blocking a scheduler thread, and never hands a borrowed slice to another
// thread.
#define WIN32_LEAN_AND_MEAN
#include <stdint.h>
#include <string.h>
#include <windows.h>
#include <winhttp.h>

static SRWLOCK lock = SRWLOCK_INIT;
static char question[512], view[16384], body[32768], reply[131072];
static size_t question_len, view_len, body_len;
static int busy, stopped, pending, result, chat;
static ULONGLONG deadline;

int pc_ask(const char *p, size_t n) {
  AcquireSRWLockExclusive(&lock);
  int ok = !busy && !pending && n && n <= sizeof question;
  if (ok) {
    memcpy(question, p, n);
    question_len = n;
    view_len = stopped = 0;
    busy = 1;
    deadline = GetTickCount64() + 45000;
  }
  ReleaseSRWLockExclusive(&lock);
  return ok;
}

int pc_analysis_read(char *out, size_t cap, int op) {
  AcquireSRWLockExclusive(&lock);
  int n = 0;
  if (op == 0 && question_len && question_len <= cap) {
    n = (int)question_len;
    memcpy(out, question, n);
    question_len = 0;
  } else if (op == 1 && view_len && view_len <= cap) {
    n = (int)view_len;
    memcpy(out, view, n);
  } else if (op == 2) {
    n = pending ? 0 : result;
    if (n > 0 && (size_t)n <= cap)
      memcpy(out, reply, n);
    else if (n > 0)
      n = -1;
  } else if (op == 1 && busy)
    n = -1;
  ReleaseSRWLockExclusive(&lock);
  return n;
}

void pc_analysis_publish(const char *p, size_t n, int done) {
  AcquireSRWLockExclusive(&lock);
  if (n <= sizeof view) {
    memcpy(view, p, n);
    view_len = n;
  }
  if (done)
    busy = 0;
  ReleaseSRWLockExclusive(&lock);
}

int pc_analysis_state(int stop) {
  AcquireSRWLockExclusive(&lock);
  if (stop && busy)
    stopped = 1;
  int state = stopped ? 1 : GetTickCount64() >= deadline ? 2 : 0;
  ReleaseSRWLockExclusive(&lock);
  return state;
}

// NVML is supplied by the NVIDIA driver. Fail closed on missing counters.
typedef struct {
  uint64_t total, free, used;
} Memory;
int pc_headroom(void) {
  MEMORYSTATUSEX ram = {sizeof ram};
  if (!GlobalMemoryStatusEx(&ram) || ram.ullAvailPhys < (8ULL << 30))
    return 1;
  HMODULE lib = LoadLibraryExW(L"nvml.dll", NULL, LOAD_LIBRARY_SEARCH_SYSTEM32);
  if (!lib)
    return 2;
  int (*init)(void) = (void *)GetProcAddress(lib, "nvmlInit_v2");
  int (*device)(unsigned, void **) =
      (void *)GetProcAddress(lib, "nvmlDeviceGetHandleByIndex_v2");
  int (*memory)(void *, Memory *) =
      (void *)GetProcAddress(lib, "nvmlDeviceGetMemoryInfo");
  int (*finish)(void) = (void *)GetProcAddress(lib, "nvmlShutdown");
  void *gpu = NULL;
  Memory m = {0};
  int rc = 2;
  if (init && device && memory && finish && !init()) {
    if (!device(0, &gpu) && !memory(gpu, &m) && m.free >= (6ULL << 30))
      rc = 0;
    finish();
  }
  FreeLibrary(lib);
  return rc;
}

// Keep a single request alive until its final handle-closing notification.
// A short wait lets Stop and the absolute deadline cancel even a stalled read.
typedef struct {
  HANDLE ready, closed;
  DWORD event, bytes;
} Completion;

static void CALLBACK notified(HINTERNET handle, DWORD_PTR context, DWORD event,
                              void *info, DWORD length) {
  Completion *c = (Completion *)context;
  if (!c)
    return;
  if (event == WINHTTP_CALLBACK_STATUS_HANDLE_CLOSING) {
    SetEvent(c->closed);
  } else if (event == WINHTTP_CALLBACK_STATUS_SENDREQUEST_COMPLETE ||
             event == WINHTTP_CALLBACK_STATUS_HEADERS_AVAILABLE ||
             event == WINHTTP_CALLBACK_STATUS_READ_COMPLETE ||
             event == WINHTTP_CALLBACK_STATUS_REQUEST_ERROR) {
    c->event = event;
    c->bytes = length;
    SetEvent(c->ready);
  }
}

static int completed(Completion *c, DWORD expected) {
  while (!pc_analysis_state(0)) {
    DWORD r = WaitForSingleObject(c->ready, 40);
    if (r != WAIT_TIMEOUT)
      return r == WAIT_OBJECT_0 && c->event == expected;
  }
  return 0;
}

static DWORD WINAPI exchange(void *unused) {
  HINTERNET session = NULL, conn = NULL, req = NULL;
  DWORD policy = WINHTTP_OPTION_REDIRECT_POLICY_NEVER, status = 0,
        len = sizeof status, got = 0, total = 0;
  Completion c = {CreateEvent(NULL, FALSE, FALSE, NULL),
                  CreateEvent(NULL, FALSE, FALSE, NULL)};
  DWORD_PTR context = (DWORD_PTR)&c;
  int subscribed = 0, rc = -1;
  if (!c.ready || !c.closed)
    goto end;
  session = WinHttpOpen(L"Hotspot/1", WINHTTP_ACCESS_TYPE_NO_PROXY, NULL, NULL,
                        WINHTTP_FLAG_ASYNC);
  if (!session || !WinHttpSetTimeouts(session, 1000, 1500, 2000, 25000))
    goto end;
  conn = WinHttpConnect(session, L"127.0.0.1", 11434, 0);
  if (!conn)
    goto end;
  req = WinHttpOpenRequest(conn, L"POST", chat ? L"/api/chat" : L"/api/show",
                           NULL, NULL, NULL, 0);
  if (!req || !WinHttpSetOption(req, WINHTTP_OPTION_REDIRECT_POLICY, &policy,
                                sizeof policy))
    goto end;
  if (!WinHttpSetOption(req, WINHTTP_OPTION_CONTEXT_VALUE, &context,
                        sizeof context) ||
      WinHttpSetStatusCallback(req, notified,
                               WINHTTP_CALLBACK_FLAG_ALL_COMPLETIONS |
                                   WINHTTP_CALLBACK_FLAG_HANDLES,
                               0) == WINHTTP_INVALID_STATUS_CALLBACK)
    goto end;
  subscribed = 1;
  if (pc_analysis_state(0) ||
      !WinHttpSendRequest(req, L"Content-Type: application/json", -1L, body,
                          (DWORD)body_len, (DWORD)body_len, context) ||
      !completed(&c, WINHTTP_CALLBACK_STATUS_SENDREQUEST_COMPLETE) ||
      !WinHttpReceiveResponse(req, NULL) ||
      !completed(&c, WINHTTP_CALLBACK_STATUS_HEADERS_AVAILABLE) ||
      !WinHttpQueryHeaders(
          req, WINHTTP_QUERY_STATUS_CODE | WINHTTP_QUERY_FLAG_NUMBER, NULL,
          &status, &len, NULL) ||
      status != 200)
    goto end;
  while (!pc_analysis_state(0) && total < sizeof reply) {
    if (!WinHttpReadData(req, reply + total, sizeof reply - total, NULL) ||
        !completed(&c, WINHTTP_CALLBACK_STATUS_READ_COMPLETE))
      break;
    got = c.bytes;
    if (got > sizeof reply - total)
      break;
    if (!got) {
      if (total)
        rc = (int)total;
      break;
    }
    total += got;
  }
end:
  if (req)
    WinHttpCloseHandle(req);
  if (subscribed)
    WaitForSingleObject(c.closed, INFINITE);
  if (c.ready)
    CloseHandle(c.ready);
  if (c.closed)
    CloseHandle(c.closed);
  if (conn)
    WinHttpCloseHandle(conn);
  if (session)
    WinHttpCloseHandle(session);
  AcquireSRWLockExclusive(&lock);
  result = rc;
  pending = 0;
  ReleaseSRWLockExclusive(&lock);
  return 0;
}

int pc_ollama(const char *p, size_t n, int is_chat) {
  AcquireSRWLockExclusive(&lock);
  if (busy && !pending && n && n <= sizeof body && !stopped &&
      GetTickCount64() < deadline) {
    chat = is_chat;
    memcpy(body, p, n);
    body_len = n;
    HANDLE h = CreateThread(NULL, 0, exchange, NULL, 0, NULL);
    if (h) {
      pending = 1;
      CloseHandle(h);
    }
  }
  int ok = pending;
  ReleaseSRWLockExclusive(&lock);
  return ok;
}
