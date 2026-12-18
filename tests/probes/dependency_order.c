#include <string.h>
#include <windows.h>

int main(int argc, char **argv)
{
    HANDLE file;
    DWORD count;
    DWORD length;

    if (argc != 4)
        return 2;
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
