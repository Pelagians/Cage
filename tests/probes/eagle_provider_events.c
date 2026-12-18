#include <windows.h>
#include <objbase.h>

int main(void)
{
    static const GUID iid = {0, 0, 0, {0xc0, 0, 0, 0, 0, 0, 0, 0x46}};
    static const GUID clsid = {0x80583925, 0xc0a1, 0x4556, {0xa0, 0x97, 0xfb, 0x53, 0x50, 0x69, 0x97, 0x43}};
    void *factory = NULL;
    HANDLE mutex = CreateMutexW(NULL, FALSE, L"CageEagleQualification");
    if (!mutex || WaitForSingleObject(mutex, 1000) != WAIT_OBJECT_0)
        return 10;
    ReleaseMutex(mutex);
    CloseHandle(mutex);
    if (FAILED(CoInitializeEx(NULL, COINIT_MULTITHREADED)))
        return 11;
    HRESULT status = CoGetClassObject(&clsid, CLSCTX_INPROC_SERVER, NULL, &iid, &factory);
    CoUninitialize();
    return status == CLASS_E_CLASSNOTAVAILABLE || status == REGDB_E_CLASSNOTREG ? 0 : 12;
}
