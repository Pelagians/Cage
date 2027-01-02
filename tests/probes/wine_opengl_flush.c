/* Exercise Wine's actual WoW64 fallback helpers without a display or GL context. */
#include "unix_wgl.c"

/* The test supplies its own backing store. Unexpected allocation fails. */
NTSTATUS WINAPI NtAllocateVirtualMemory(HANDLE h, PVOID *p, ULONG_PTR z, SIZE_T *s, ULONG t, ULONG v) { abort(); }
NTSTATUS WINAPI NtFreeVirtualMemory(HANDLE h, PVOID *p, SIZE_T *s, ULONG t) { abort(); }
int __cdecl __wine_dbg_output(const char *s) { return 0; }
int __cdecl __wine_dbg_header(enum __wine_debug_class c, struct __wine_debug_channel *ch, const char *f) { return -1; }

int main(void)
{
    unsigned char host[16], backing[32], *p;
    int untouched;
    TEB teb = {0};
    struct buffer b = { .vm_ptr = backing, .vm_size = sizeof(backing), .size = sizeof(host) };
    GLbitfield access = GL_MAP_WRITE_BIT | GL_MAP_FLUSH_EXPLICIT_BIT;

    assert((uintptr_t)host > UINT32_MAX);
    memset(host, 1, sizeof(host));
    memset(backing, 2, sizeof(backing));
    p = wow64_map_buffer(&teb, &b, GL_ARRAY_BUFFER, 0, 3, 12, access | GL_MAP_UNSYNCHRONIZED_BIT, host + 3);
    assert(p == backing + 3);
    untouched = p[0] == 2;
    memset(p, 4, 12);
    flush_buffer(&teb, &b, 2, 3);
    if (host[5] != 4) return 7; /* Reproduced on the unpatched source. */
    assert(untouched && host[4] == 1 && host[7] == 4 && host[8] == 1);
    p[2] = 6;
    flush_buffer(&teb, &b, 11, 1);
    flush_buffer(&teb, &b, SIZE_MAX, 2);
    flush_buffer(&teb, &b, 0, SIZE_MAX);
    flush_buffer(&teb, &b, 11, 2);
    assert(wow64_unmap_buffer(&teb, &b));
    assert(host[5] == 4 && host[14] == 4 && host[13] == 1 && host[15] == 1 && host[3] == 1);

    p = wow64_map_buffer(&teb, &b, GL_ARRAY_BUFFER, 0, 0, 16, access | GL_MAP_READ_BIT, host);
    assert(!memcmp(p, host, 16));
    p[4] = 8;
    p[5] = 7;
    flush_buffer(&teb, &b, 4, 1);
    assert(wow64_unmap_buffer(&teb, &b));
    assert(host[4] == 8 && host[5] == 4);

    p = wow64_map_buffer(&teb, &b, GL_ARRAY_BUFFER, 0, 0, 16, GL_MAP_WRITE_BIT, host);
    p[12] = 9;
    assert(wow64_unmap_buffer(&teb, &b));
    assert(host[12] == 9 && host[4] == 8);
    p = wow64_map_buffer(&teb, &b, GL_ARRAY_BUFFER, 0, 0, 16, GL_MAP_READ_BIT, host);
    assert(!memcmp(p, host, 16));
    assert(wow64_unmap_buffer(&teb, &b));
    return 0;
}
