/* SPDX-License-Identifier: GPL-3.0-only */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <shellapi.h>

int WINAPI wWinMain(HINSTANCE instance, HINSTANCE previous, LPWSTR command, int show) {
    (void)previous; (void)command; (void)show;
    int count;
    wchar_t **args = CommandLineToArgvW(GetCommandLineW(), &count);
    if (!args || count != 2) return 41;
    HWND window = CreateWindowExW(0, L"STATIC", L"Cage GUI shim fixture",
                                  WS_OVERLAPPEDWINDOW | WS_VISIBLE, 5, 5, 300, 150, NULL, NULL, instance, NULL);
    if (!window || !IsWindowVisible(window)) return 42;
    HANDLE file = CreateFileW(args[1], GENERIC_WRITE, 0, NULL, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, NULL);
    LocalFree(args);
    if (file == INVALID_HANDLE_VALUE) return 43;
    DWORD bytes;
    BOOL ok = WriteFile(file, "GUI-visible\n", 12, &bytes, NULL);
    CloseHandle(file);
    DestroyWindow(window);
    return ok && bytes == 12 ? 0 : 44;
}
