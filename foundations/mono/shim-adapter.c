/* SPDX-License-Identifier: GPL-3.0-only
 * Chocolatey's generator CLI adapted to the separately built Scoop Shim 1.2.
 */
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <stdio.h>
#include <wchar.h>

enum { capacity = 32768, console_resource = 101, gui_resource = 102, config_resource = 103 };

static wchar_t executable[capacity], output[capacity], target[capacity];
static wchar_t temporary[capacity], config[capacity * 2];
static char utf8[capacity * 6];

static int failure(const char *message) {
    fprintf(stderr, "Cage Scoop shim adapter: %s\n", message);
    return 1;
}

static int same(const wchar_t *a, const wchar_t *b) {
    return CompareStringOrdinal(a, -1, b, -1, TRUE) == CSTR_EQUAL;
}

static int write_temporary(const wchar_t *destination, const void *data, DWORD size) {
    if (swprintf(temporary, capacity, L"%ls.%lu.tmp", destination, GetCurrentProcessId()) < 0)
        return 0;
    HANDLE file = CreateFileW(temporary, GENERIC_WRITE, 0, NULL, CREATE_NEW, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE)
        return 0;
    DWORD written = 0;
    BOOL ok = WriteFile(file, data, size, &written, NULL) && written == size && FlushFileBuffers(file);
    CloseHandle(file);
    if (!ok) {
        DeleteFileW(temporary);
        return 0;
    }
    return 1;
}

static int absolute(const wchar_t *path) {
    return path[0] && path[1] == L':' && (path[2] == L'\\' || path[2] == L'/');
}

static int local_path(const wchar_t *path) {
    if (!path[0] || path[0] == L'/' || path[0] == L'\\' || wcspbrk(path, L"\r\n\"%"))
        return 0;
    return !wcschr(path, L':') || (absolute(path) && !wcschr(path + 2, L':'));
}

int wmain(int argc, wchar_t **argv) {
    const wchar_t *output_arg = NULL, *target_arg = NULL, *command = NULL, *icon = NULL;
    int gui = 0;
    for (int i = 1; i < argc; i++) {
        wchar_t *option = argv[i];
        wchar_t *value = wcschr(option, L'=');
        if (value)
            *value++ = 0;
        if (same(option, L"-?") || same(option, L"-h") || same(option, L"--help")) {
            puts("Cage Scoop shim adapter: --path PATH --output EXE [--command ARGS] [--gui]");
            return 0;
        }
        if (!value && (same(option, L"-gui") || same(option, L"--gui"))) {
            gui = 1;
            continue;
        }
        if (!value && (same(option, L"-debug") || same(option, L"--debug")))
            continue;
        const wchar_t **slot;
        if (same(option, L"-o") || same(option, L"--output")) slot = &output_arg;
        else if (same(option, L"-p") || same(option, L"--path")) slot = &target_arg;
        else if (same(option, L"-c") || same(option, L"--command")) slot = &command;
        else if (same(option, L"-i") || same(option, L"--iconpath")) slot = &icon;
        else return failure("unknown argument");
        if (*slot || (!value && i + 1 >= argc))
            return failure("missing or duplicate option");
        *slot = value ? value : argv[++i];
    }
    if (!output_arg || !target_arg || !local_path(output_arg) || !local_path(target_arg) ||
        (command && wcspbrk(command, L"\r\n")))
        return failure("invalid output, target, or extra arguments");
    DWORD size = GetModuleFileNameW(NULL, executable, capacity);
    if (!size || size >= capacity) return failure("cannot resolve generator location");
    wchar_t *slash = wcsrchr(executable, L'\\');
    if (!slash) return failure("generator path is not absolute");
    slash[1] = 0;
    int chars = swprintf(target, capacity, L"%ls%ls", absolute(output_arg) ? L"" : executable, output_arg);
    if (chars < 0) return failure("output path too long");
    size = GetFullPathNameW(target, capacity, output, NULL);
    if (!size || size >= capacity || size <= 4 || !same(output + size - 4, L".exe"))
        return failure("output must end in .exe");
    wcscpy(executable, output);
    wcsrchr(executable, L'\\')[1] = 0;
    chars = swprintf(temporary, capacity, L"%ls%ls", absolute(target_arg) ? L"" : executable, target_arg);
    if (chars < 0) return failure("target path too long");
    size = GetFullPathNameW(temporary, capacity, target, NULL);
    if (!size || size >= capacity || same(target, output))
        return failure("invalid target path");
    DWORD attributes = GetFileAttributesW(target);
    if (attributes == INVALID_FILE_ATTRIBUTES || (attributes & FILE_ATTRIBUTE_DIRECTORY))
        return failure("target does not exist or is not a file");
    const wchar_t *path_value = absolute(target_arg) ? target : target_arg;
    chars = swprintf(config, sizeof(config) / sizeof(*config), L"path = \"%ls%ls\"\n%ls%ls%ls",
                     absolute(target_arg) ? L"" : L"%~dp0", path_value,
                     command ? L"args = " : L"", command ? command : L"", command ? L"\n" : L"");
    if (chars < 0) return failure("configuration too long");
    int bytes = WideCharToMultiByte(CP_UTF8, WC_ERR_INVALID_CHARS, config, chars, utf8, sizeof(utf8), NULL, NULL);
    if (!bytes) return failure("invalid UTF-16 in configuration");
    HRSRC resource = FindResourceW(NULL, MAKEINTRESOURCEW(gui ? gui_resource : console_resource), MAKEINTRESOURCEW(10));
    if (!resource) return failure("launcher resource missing");
    DWORD launcher_size = SizeofResource(NULL, resource);
    const void *launcher = LockResource(LoadResource(NULL, resource));
    if (!launcher || !launcher_size || !write_temporary(output, launcher, launcher_size))
        return failure("could not write temporary launcher");
    HANDLE update = BeginUpdateResourceW(temporary, FALSE);
    int ready = 0;
    if (update) {
        BOOL written = UpdateResourceW(update, MAKEINTRESOURCEW(10), MAKEINTRESOURCEW(config_resource),
                                       MAKELANGID(LANG_ENGLISH, SUBLANG_ENGLISH_US), utf8, (DWORD)bytes);
        ready = EndUpdateResourceW(update, !written) && written;
    }
    if (!ready || !MoveFileExW(temporary, output, MOVEFILE_REPLACE_EXISTING | MOVEFILE_WRITE_THROUGH)) {
        DeleteFileW(temporary);
        return failure("could not publish configured launcher");
    }
    return 0;
}
