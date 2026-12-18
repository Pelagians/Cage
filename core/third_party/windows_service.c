/* SPDX-License-Identifier: GPL-3.0-only
 * Native DWORD and HRESULT receipts for Cage's Windows servicing module.
 */
#include <windows.h>
#include <msi.h>
#include <msiquery.h>
#include <stdio.h>
#include <wchar.h>

static DWORD execute(const wchar_t *path, wchar_t *command, BOOL *exited)
{
    STARTUPINFOW startup = { .cb = sizeof(startup) };
    PROCESS_INFORMATION process;
    DWORD code;

    *exited = FALSE;
    if (!CreateProcessW(path, command, NULL, NULL, FALSE, 0, NULL, NULL, &startup, &process))
        return GetLastError();
    CloseHandle(process.hThread);
    if (WaitForSingleObject(process.hProcess, INFINITE) != WAIT_OBJECT_0 ||
        !GetExitCodeProcess(process.hProcess, &code))
        code = GetLastError();
    else
        *exited = TRUE;
    CloseHandle(process.hProcess);
    return code;
}

static DWORD scoped_exe(const wchar_t *path, const wchar_t *version, wchar_t *command,
                        BOOL *restored, BOOL *exited)
{
    wchar_t key_name[512];
    const wchar_t *name = wcsrchr(path, L'\\');
    HKEY key;
    DWORD previous_type, previous_size, disposition;
    BYTE previous[4096];
    LONG saved, changed;
    DWORD code;

    *restored = FALSE;
    *exited = FALSE;
    if (!wcscmp(version, L"-")) {
        *restored = TRUE;
        return execute(path, command, exited);
    }
    if (!name || swprintf(key_name, ARRAYSIZE(key_name), L"Software\\Wine\\AppDefaults\\%ls", name + 1) < 0)
        return ERROR_INVALID_PARAMETER;
    changed = RegCreateKeyExW(HKEY_CURRENT_USER, key_name, 0, NULL, 0,
                              KEY_QUERY_VALUE | KEY_SET_VALUE, NULL, &key, &disposition);
    if (changed)
        return changed;
    previous_size = sizeof(previous);
    saved = RegQueryValueExW(key, L"Version", NULL, &previous_type, previous, &previous_size);
    if (saved != ERROR_SUCCESS && saved != ERROR_FILE_NOT_FOUND) {
        RegCloseKey(key);
        return saved;
    }
    changed = RegSetValueExW(key, L"Version", 0, REG_SZ, (const BYTE *)version,
                            (DWORD)((wcslen(version) + 1) * sizeof(wchar_t)));
    code = changed ? (DWORD)changed : execute(path, command, exited);
    if (!changed) {
        if (!saved)
            changed = RegSetValueExW(key, L"Version", 0, previous_type, previous, previous_size);
        else
            changed = RegDeleteValueW(key, L"Version");
        *restored = changed == ERROR_SUCCESS;
    }
    RegCloseKey(key);
    if (*restored && disposition == REG_CREATED_NEW_KEY) {
        /* Preserve additions by the installer; remove an empty key only. */
        DWORD subkeys, values;
        if (!RegOpenKeyExW(HKEY_CURRENT_USER, key_name, 0, KEY_READ, &key)) {
            changed = RegQueryInfoKeyW(key, NULL, NULL, NULL, &subkeys, NULL, NULL,
                                       &values, NULL, NULL, NULL, NULL);
            RegCloseKey(key);
            if (!changed && !subkeys && !values)
                *restored = !RegDeleteKeyW(HKEY_CURRENT_USER, key_name);
        }
    }
    return code;
}

static DWORD registration(const wchar_t *path, const char *symbol)
{
    HMODULE library = LoadLibraryExW(path, NULL, LOAD_WITH_ALTERED_SEARCH_PATH);
    DWORD code;
    HRESULT (WINAPI *operation)(void);

    if (!library)
        return HRESULT_FROM_WIN32(GetLastError());
    operation = (void *)GetProcAddress(library, symbol);
    code = operation ? (DWORD)operation() : (DWORD)HRESULT_FROM_WIN32(ERROR_PROC_NOT_FOUND);
    FreeLibrary(library);
    return code;
}

static UINT msi_product(const wchar_t *path, const wchar_t *expected)
{
    MSIHANDLE database = 0, query = 0, product = 0;
    wchar_t actual[39];
    DWORD length = ARRAYSIZE(actual);
    UINT result = MsiOpenDatabaseW(path, MSIDBOPEN_READONLY, &database);

    if (!result)
        result = MsiDatabaseOpenViewW(database,
            L"SELECT `Value` FROM `Property` WHERE `Property` = 'ProductCode'", &query);
    if (!result)
        result = MsiViewExecute(query, 0);
    if (!result)
        result = MsiViewFetch(query, &product);
    if (!result)
        result = MsiRecordGetStringW(product, 1, actual, &length);
    if (!result && _wcsicmp(actual, expected))
        result = ERROR_INSTALL_PACKAGE_INVALID;
    if (product)
        MsiCloseHandle(product);
    if (query)
        MsiCloseHandle(query);
    if (database)
        MsiCloseHandle(database);
    return result;
}

int wmain(int argc, wchar_t **argv)
{
    DWORD code;
    int before = -99, after = -99;
    BOOL state_ok = TRUE, restored = TRUE;
    BOOL restart_allowed;

    if (argc < 4)
        return 64;
    restart_allowed = !wcscmp(argv[2], L"receipt-only") || !wcscmp(argv[2], L"wine-reboot");
    if (!wcscmp(argv[1], L"msi-install") && argc == 5) {
        MsiSetInternalUI(INSTALLUILEVEL_NONE, NULL);
        before = MsiQueryProductStateW(argv[4]);
        code = msi_product(argv[3], argv[4]);
        if (!code)
            code = MsiInstallProductW(argv[3], L"REBOOT=ReallySuppress");
        after = MsiQueryProductStateW(argv[4]);
        state_ok = (!code || code == 3010) && after == INSTALLSTATE_DEFAULT;
    } else if (!wcscmp(argv[1], L"msi-remove") && argc == 4) {
        MsiSetInternalUI(INSTALLUILEVEL_NONE, NULL);
        before = MsiQueryProductStateW(argv[3]);
        code = before == INSTALLSTATE_DEFAULT ?
            MsiConfigureProductExW(argv[3], INSTALLLEVEL_DEFAULT, INSTALLSTATE_ABSENT,
                                   L"REBOOT=ReallySuppress REMOVE=ALL") : ERROR_UNKNOWN_PRODUCT;
        after = MsiQueryProductStateW(argv[3]);
        state_ok = before == INSTALLSTATE_DEFAULT &&
                   (after == INSTALLSTATE_UNKNOWN || after == INSTALLSTATE_ABSENT);
    } else if (!wcscmp(argv[1], L"exe") && argc == 6) {
        code = scoped_exe(argv[3], argv[4], argv[5], &restored, &state_ok);
    } else if (!wcscmp(argv[1], L"com-register") && argc == 4) {
        code = registration(argv[3], "DllRegisterServer");
    } else if (!wcscmp(argv[1], L"com-unregister") && argc == 4) {
        code = registration(argv[3], "DllUnregisterServer");
    } else {
        return 64;
    }
    printf("CAGE_WINDOWS_SERVICE code=%lu before=%d after=%d state=%d restored=%d restart=%d\n",
           (unsigned long)code, before, after, (int)state_ok, (int)restored, code == 3010);
    return (state_ok && restored && (code == 0 || (restart_allowed && code == 3010))) ? 0 : 65;
}
