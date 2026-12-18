/* SPDX-License-Identifier: GPL-3.0-only */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <wchar.h>

int wmain(int argc, wchar_t **argv) {
    wchar_t cwd[1024], token[100];
    if (argc == 3 && !wcscmp(argv[1], L"--package") && !wcscmp(argv[2], L"space argument")) {
        printf("PACKAGE-%u\n", (unsigned)(8 * sizeof(void *)));
        return 37;
    }
    if (argc == 2 && wcscmp(argv[1], L"--sleep") == 0) {
        FILE *marker = fopen("sleep.started", "w");
        if (!marker) return 45;
        fprintf(marker, "%lu\n", GetCurrentProcessId());
        fclose(marker);
        Sleep(15000);
        marker = fopen("sleep.finished", "w");
        if (marker) fclose(marker);
        return 74;
    }
    if (argc != 7 || wcscmp(argv[1], L"fixed") || wcscmp(argv[2], L"fixed space") ||
        wcscmp(argv[3], L"") || wcscmp(argv[4], L"two words") ||
        wcscmp(argv[5], L"backslash\\") || wcscmp(argv[6], L"inner\"quote"))
        return 41;
    if (!GetCurrentDirectoryW(1024, cwd) || wcscmp(cwd, L"C:\\Shim Lab\\cwd"))
        return 42;
    if (!GetEnvironmentVariableW(L"CAGE_SHIM_PROBE", token, 100) || wcscmp(token, L"inherited"))
        return 43;
    if (getchar() != 'Y')
        return 44;
    printf("STDOUT-%u\n", (unsigned)(8 * sizeof(void *)));
    fputs("STDERR\n", stderr);
    return 4660;
}
