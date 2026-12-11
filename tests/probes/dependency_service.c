#include <windows.h>
#include <winternl.h>
#include <string.h>

#ifdef COM_FIXTURE
#ifdef _WIN64
#define MARKER "amd64"
#else
#define MARKER "x86"
#endif

__declspec(dllexport) HRESULT WINAPI DllRegisterServer(void)
{
    HKEY key;
    DWORD count;
    HANDLE file;
    const char CLSID[] = "Software\\Classes\\CLSID\\{B7536931-02E2-48B2-A966-51300DEF0001}\\InprocServer32";
    const char module[] = "cage-com-" MARKER ".dll";
    LONG result = RegCreateKeyExA(HKEY_CURRENT_USER, CLSID, 0, NULL, 0, KEY_SET_VALUE, NULL, &key, NULL);
    if (result)
        return HRESULT_FROM_WIN32(result);
    result = RegSetValueExA(key, NULL, 0, REG_SZ, (const BYTE *)module, sizeof(module));
    RegCloseKey(key);
    if (result)
        return HRESULT_FROM_WIN32(result);
    file = CreateFileA("C:\\com-" MARKER ".txt", GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, 0, NULL);
    if (file == INVALID_HANDLE_VALUE)
        return HRESULT_FROM_WIN32(GetLastError());
    result = WriteFile(file, MARKER, sizeof(MARKER) - 1, &count, NULL);
    CloseHandle(file);
    return result && count == sizeof(MARKER) - 1 ? S_OK : E_FAIL;
}

__declspec(dllexport) HRESULT WINAPI DllUnregisterServer(void)
{
    LONG result = RegDeleteTreeA(HKEY_CURRENT_USER,
        "Software\\Classes\\CLSID\\{B7536931-02E2-48B2-A966-51300DEF0001}");
    if (result)
        return HRESULT_FROM_WIN32(result);
    return DeleteFileA("C:\\com-" MARKER ".txt") ? S_OK : HRESULT_FROM_WIN32(GetLastError());
}
#else
int main(int argc, char **argv)
{
    RTL_OSVERSIONINFOW version = { .dwOSVersionInfoSize = sizeof(version) };
    LONG (WINAPI *query)(RTL_OSVERSIONINFOW *);
    BOOL win7;
    HANDLE file;
    DWORD count;
    const char *marker;

    if (argc != 2)
        return 61;
    query = (void *)GetProcAddress(GetModuleHandleW(L"ntdll.dll"), "RtlGetVersion");
    if (!query || query(&version))
        return 62;
    win7 = version.dwMajorVersion == 6 && version.dwMinorVersion == 1;
    if (win7 != !strcmp(argv[1], "scoped"))
        return 63;
    marker = win7 ? "scoped" : "restored";
    file = CreateFileA(win7 ? "C:\\scope.txt" : "C:\\restored.txt", GENERIC_WRITE,
                       0, NULL, CREATE_ALWAYS, 0, NULL);
    if (file == INVALID_HANDLE_VALUE || !WriteFile(file, marker, (DWORD)strlen(marker), &count, NULL))
        return 64;
    CloseHandle(file);
    if (win7) {
        HKEY key;
        const char command[] = "C:\\windows\\system32\\cmd.exe /d /c echo restarted>C:\\restart-proof.txt";
        LONG result = RegCreateKeyExA(HKEY_LOCAL_MACHINE,
            "Software\\Microsoft\\Windows\\CurrentVersion\\RunOnce", 0, NULL, 0,
            KEY_SET_VALUE | KEY_WOW64_64KEY, NULL, &key, NULL);
        if (result)
            return 66;
        result = RegSetValueExA(key, "CageRestartFixture", 0, REG_SZ,
                               (const BYTE *)command, sizeof(command));
        RegCloseKey(key);
        if (result)
            return 67;
    }
    return win7 ? 3010 : 0;
}
#endif
