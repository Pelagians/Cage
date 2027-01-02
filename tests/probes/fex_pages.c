/* Run real x86 code on the initial thread and a new guest thread. */
#include <windows.h>
#include <stdio.h>

static DWORD WINAPI worker(void *unused)
{
    (void)unused;
    return GetCurrentThreadId();
}

int main(void)
{
    DWORD id, result;
    HANDLE thread = CreateThread(NULL, 0, worker, NULL, 0, &id);
    if (!thread || WaitForSingleObject(thread, 10000) != WAIT_OBJECT_0 ||
        !GetExitCodeThread(thread, &result) || result != id || !CloseHandle(thread))
        return 1;
    printf("FEX pages %u %04lx %04lx\n", (unsigned)(8 * sizeof(void *)), GetCurrentThreadId(), id);
    return 0;
}
