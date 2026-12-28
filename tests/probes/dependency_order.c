#include <string.h>
#include <windows.h>

int main(int argc, char **argv)
{
    HANDLE file;
    DWORD count;
    DWORD length;

    if (argc != 4)
        return 2;
#ifdef PORTABLE_GUI
    HWND window = CreateWindowA("STATIC", "Cage PE32", WS_POPUP | WS_VISIBLE,
                                0, 0, 64, 64, NULL, NULL, NULL, NULL);
    if (!window || sizeof(void *) != 4) return 8;
    UpdateWindow(window);
    HDC dc = GetDC(window);
    COLORREF color = RGB(0, 255, 0);
    if (!dc || SetPixel(dc, 2, 2, color) != color || GetPixel(dc, 2, 2) != color) return 9;
    ReleaseDC(window, dc);
    DestroyWindow(window);
#endif
    if (argv[1][0] != '-') {
        char first;

        file = CreateFileA(argv[1], GENERIC_READ, FILE_SHARE_READ, NULL,
                           OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
        if (file == INVALID_HANDLE_VALUE)
            return 3;
        if (!ReadFile(file, &first, 1, &count, NULL) || count != 1)
            return 4;
        CloseHandle(file);
    }
    file = CreateFileA(argv[2], GENERIC_WRITE, 0, NULL, CREATE_ALWAYS,
                       FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE)
        return 5;
    length = (DWORD)strlen(argv[3]);
    if (!WriteFile(file, argv[3], length, &count, NULL) || count != length)
        return 6;
    return CloseHandle(file) ? 0 : 7;
}
