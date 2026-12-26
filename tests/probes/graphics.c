/* SPDX-License-Identifier: GPL-3.0-only
 * MinGW: x86_64-w64-mingw32-gcc graphics.c -o graphics.exe -lopengl32 -lgdi32
 * Check actual WGL dispatch and two distinct pixels without a benchmark suite.
 */
#include <windows.h>
#include <GL/gl.h>
#include <stdio.h>
#include <string.h>

int main(int argc, char **argv) {
    HWND window = CreateWindowA("STATIC", "Cage OpenGL", WS_POPUP,
                                0, 0, 32, 32, NULL, NULL, NULL, NULL);
    if (!window) return 1;
    HDC dc = GetDC(window);
    PIXELFORMATDESCRIPTOR p = {0};
    p.nSize = sizeof(p);
    p.nVersion = 1;
    p.dwFlags = PFD_DRAW_TO_WINDOW | PFD_SUPPORT_OPENGL | PFD_DOUBLEBUFFER;
    p.iPixelType = PFD_TYPE_RGBA;
    p.cColorBits = 24;
    int format = ChoosePixelFormat(dc, &p);
    if (!format || !SetPixelFormat(dc, format, &p)) return 2;
    HGLRC context = wglCreateContext(dc);
    if (!context || !wglMakeCurrent(dc, context)) return 3;
    const char *name = (const char *)glGetString(GL_RENDERER);
    if (!name) return 4;
    printf("WGL %s / %s\n", name, (const char *)glGetString(GL_VERSION));
    glClearColor(1, 0, 0, 1);
    glClear(GL_COLOR_BUFFER_BIT);
    glEnable(GL_SCISSOR_TEST);
    glScissor(16, 0, 16, 32);
    glClearColor(0, 1, 0, 1);
    glClear(GL_COLOR_BUFFER_BIT);
    unsigned char pixels[8] = {0};
    glReadPixels(15, 8, 2, 1, GL_RGBA, GL_UNSIGNED_BYTE, pixels);
    if (glGetError() || memcmp(pixels, "\xff\0\0", 3) || memcmp(pixels+4, "\0\xff\0", 3)) return 5;
    if (argc == 2 && !strstr(name, argv[1])) return 6;
    puts("pixels OK");
    wglMakeCurrent(NULL, NULL);
    wglDeleteContext(context);
    ReleaseDC(window, dc);
    DestroyWindow(window);
    return 0;
}
