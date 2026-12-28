/* SPDX-License-Identifier: GPL-3.0-only
 * Build both widths with tests/smoke-direct3d.sh. The x64 parent waits for
 * a real i686 process in the same win64 prefix before exercising D3D11/12.
 */
#define COBJMACROS
#define WIDL_C_INLINE_WRAPPERS
#include <windows.h>
#include <initguid.h>
#include <bcrypt.h>
#include <d3d9.h>
#ifdef _WIN64
#include <d3d11.h>
#include <d3d12.h>
#endif
#include <stdio.h>

#define CHECK(call) do { HRESULT hr = (call); if (FAILED(hr)) { \
    fprintf(stderr, "%s failed (0x%08lx)\n", #call, hr); return 1; \
} } while (0)

static int test9(HWND window) {
    IDirect3D9 *api = Direct3DCreate9(D3D_SDK_VERSION);
    if (!api) return 1;
    D3DADAPTER_IDENTIFIER9 adapter;
    CHECK(IDirect3D9_GetAdapterIdentifier(api, 0, 0, &adapter));
    printf("D3D9 PE%u adapter: %s\n", (unsigned)sizeof(void *) * 8, adapter.Description);
    IDirect3DDevice9 *device;
    D3DPRESENT_PARAMETERS pp = {.Windowed = TRUE, .hDeviceWindow = window,
        .BackBufferWidth = 64, .BackBufferHeight = 64, .BackBufferFormat = D3DFMT_A8R8G8B8,
        .SwapEffect = D3DSWAPEFFECT_DISCARD, .PresentationInterval = D3DPRESENT_INTERVAL_IMMEDIATE};
    CHECK(IDirect3D9_CreateDevice(api, 0, D3DDEVTYPE_HAL, window, D3DCREATE_HARDWARE_VERTEXPROCESSING, &pp, &device));
    IDirect3DSurface9 *back, *readback;
    CHECK(IDirect3DDevice9_GetBackBuffer(device, 0, 0, D3DBACKBUFFER_TYPE_MONO, &back));
    CHECK(IDirect3DDevice9_CreateOffscreenPlainSurface(device, 64, 64, pp.BackBufferFormat,
                                                       D3DPOOL_SYSTEMMEM, &readback, NULL));
    CHECK(IDirect3DDevice9_Clear(device, 0, NULL, D3DCLEAR_TARGET, 0xff0000ff, 1.0f, 0));
    CHECK(IDirect3DDevice9_GetRenderTargetData(device, back, readback));
    D3DLOCKED_RECT pixels;
    CHECK(IDirect3DSurface9_LockRect(readback, &pixels, NULL, D3DLOCK_READONLY));
    DWORD pixel = *(DWORD *)pixels.pBits;
    CHECK(IDirect3DSurface9_UnlockRect(readback));
    CHECK(IDirect3DDevice9_Present(device, NULL, NULL, NULL, NULL));
    IDirect3DSurface9_Release(readback);
    IDirect3DSurface9_Release(back);
    IDirect3DDevice9_Release(device);
    IDirect3D9_Release(api);
    if (pixel != 0xff0000ff) return 1;

    // Bind the module in this process, including WoW64 file redirection.
    HMODULE dll = GetModuleHandleA("d3d9.dll");
    char path[MAX_PATH];
    DWORD n = dll ? GetModuleFileNameA(dll, path, MAX_PATH) : 0;
    if (!n || n >= MAX_PATH) return 1;
    IMAGE_DOS_HEADER *dos = (IMAGE_DOS_HEADER *)dll;
    IMAGE_NT_HEADERS *nt = (IMAGE_NT_HEADERS *)((BYTE *)dll + dos->e_lfanew);
    if (nt->FileHeader.Machine != (sizeof(void *) == 8 ? IMAGE_FILE_MACHINE_AMD64 : IMAGE_FILE_MACHINE_I386))
        return 1;
    HANDLE file = CreateFileA(path, GENERIC_READ, FILE_SHARE_READ | FILE_SHARE_DELETE, NULL,
                              OPEN_EXISTING, FILE_ATTRIBUTE_NORMAL, NULL);
    if (file == INVALID_HANDLE_VALUE) return 1;
    BCRYPT_ALG_HANDLE alg;
    BCRYPT_HASH_HANDLE hash;
    BYTE bytes[16384], digest[32];
    CHECK(BCryptOpenAlgorithmProvider(&alg, BCRYPT_SHA256_ALGORITHM, NULL, 0));
    CHECK(BCryptCreateHash(alg, &hash, NULL, 0, NULL, 0, 0));
    do {
        if (!ReadFile(file, bytes, sizeof(bytes), &n, NULL)) return 1;
        if (n) CHECK(BCryptHashData(hash, bytes, n, 0));
    } while (n);
    CloseHandle(file);
    CHECK(BCryptFinishHash(hash, digest, sizeof(digest), 0));
    BCryptDestroyHash(hash);
    BCryptCloseAlgorithmProvider(alg, 0);
    printf("D3D9 PE%u blue pixel + present OK %s ", (unsigned)sizeof(void *) * 8, path);
    for (unsigned i = 0; i < sizeof(digest); ++i) printf("%02x", digest[i]);
    puts("");
    return 0;
}

#ifdef _WIN64
static int child32(void) {
    STARTUPINFOA startup = {.cb = sizeof(startup)};
    PROCESS_INFORMATION process;
    char command[] = "C:\\Demo\\direct3d32.exe";
    if (!CreateProcessA(command, NULL, NULL, NULL, TRUE, 0, NULL, NULL, &startup, &process)) return 1;
    DWORD code = 1;
    if (WaitForSingleObject(process.hProcess, 60000) != WAIT_OBJECT_0 ||
        !GetExitCodeProcess(process.hProcess, &code)) return 1;
    CloseHandle(process.hThread);
    CloseHandle(process.hProcess);
    printf("PE32 child exit %lu\n", code);
    return code != 0;
}

static int prefix_dll(const char *name) {
    char path[MAX_PATH], expected[MAX_PATH];
    HMODULE dll = GetModuleHandleA(name);
    DWORD n = dll ? GetModuleFileNameA(dll, path, MAX_PATH) : 0;
    int m = snprintf(expected, MAX_PATH, "C:\\windows\\system32\\%s", name);
    if (!n || n >= MAX_PATH || m < 0 || m >= MAX_PATH || _stricmp(path, expected)) {
        fprintf(stderr, "Expected prefix %s\n", name);
        return 1;
    }
    puts(path);
    return 0;
}

static int test11(IDXGIAdapter *adapter, DXGI_SWAP_CHAIN_DESC desc) {
    ID3D11Device *device;
    ID3D11DeviceContext *ctx;
    IDXGISwapChain *swap;
    CHECK(D3D11CreateDeviceAndSwapChain(adapter, D3D_DRIVER_TYPE_UNKNOWN, NULL, 0,
        NULL, 0, D3D11_SDK_VERSION, &desc, &swap, &device, NULL, &ctx));
    ID3D11Texture2D *back, *staging;
    ID3D11RenderTargetView *rtv;
    CHECK(IDXGISwapChain_GetBuffer(swap, 0, &IID_ID3D11Texture2D, (void **)&back));
    CHECK(ID3D11Device_CreateRenderTargetView(device, (ID3D11Resource *)back, NULL, &rtv));
    const float red[] = {1, 0, 0, 1};
    ID3D11DeviceContext_ClearRenderTargetView(ctx, rtv, red);
    D3D11_TEXTURE2D_DESC texture;
    ID3D11Texture2D_GetDesc(back, &texture);
    texture.Usage = D3D11_USAGE_STAGING;
    texture.CPUAccessFlags = D3D11_CPU_ACCESS_READ;
    texture.BindFlags = texture.MiscFlags = 0;
    CHECK(ID3D11Device_CreateTexture2D(device, &texture, NULL, &staging));
    ID3D11DeviceContext_CopyResource(ctx, (ID3D11Resource *)staging, (ID3D11Resource *)back);
    D3D11_MAPPED_SUBRESOURCE map;
    CHECK(ID3D11DeviceContext_Map(ctx, (ID3D11Resource *)staging, 0, D3D11_MAP_READ, 0, &map));
    int mismatch = memcmp(map.pData, "\xff\0\0\xff", 4);
    ID3D11DeviceContext_Unmap(ctx, (ID3D11Resource *)staging, 0);
    CHECK(IDXGISwapChain_Present(swap, 0, 0));
    ID3D11Texture2D_Release(staging);
    ID3D11RenderTargetView_Release(rtv);
    ID3D11Texture2D_Release(back);
    IDXGISwapChain_Release(swap);
    ID3D11DeviceContext_Release(ctx);
    ID3D11Device_Release(device);
    if (mismatch || prefix_dll("d3d11.dll")) return 1;
    puts("D3D11 red pixel + present OK");
    return 0;
}

static void transition(ID3D12GraphicsCommandList *list, ID3D12Resource *target,
                       D3D12_RESOURCE_STATES before, D3D12_RESOURCE_STATES after) {
    D3D12_RESOURCE_BARRIER barrier = {.Type = D3D12_RESOURCE_BARRIER_TYPE_TRANSITION};
    barrier.Transition = (D3D12_RESOURCE_TRANSITION_BARRIER){target, 0, before, after};
    ID3D12GraphicsCommandList_ResourceBarrier(list, 1, &barrier);
}

static int test12(IDXGIFactory *factory, IDXGIAdapter *adapter, DXGI_SWAP_CHAIN_DESC desc) {
    ID3D12Device *device;
    CHECK(D3D12CreateDevice((IUnknown *)adapter, D3D_FEATURE_LEVEL_11_0,
                            &IID_ID3D12Device, (void **)&device));
    if (prefix_dll("d3d12.dll") || prefix_dll("d3d12core.dll")) return 1;
    ID3D12CommandQueue *queue;
    D3D12_COMMAND_QUEUE_DESC q = {.Type = D3D12_COMMAND_LIST_TYPE_DIRECT};
    CHECK(ID3D12Device_CreateCommandQueue(device, &q, &IID_ID3D12CommandQueue, (void **)&queue));
    IDXGISwapChain *swap;
    CHECK(IDXGIFactory_CreateSwapChain(factory, (IUnknown *)queue, &desc, &swap));
    ID3D12Resource *back, *readback;
    CHECK(IDXGISwapChain_GetBuffer(swap, 0, &IID_ID3D12Resource, (void **)&back));
    ID3D12DescriptorHeap *heap;
    D3D12_DESCRIPTOR_HEAP_DESC h = {.Type = D3D12_DESCRIPTOR_HEAP_TYPE_RTV, .NumDescriptors = 1};
    CHECK(ID3D12Device_CreateDescriptorHeap(device, &h, &IID_ID3D12DescriptorHeap, (void **)&heap));
    D3D12_CPU_DESCRIPTOR_HANDLE rtv = ID3D12DescriptorHeap_GetCPUDescriptorHandleForHeapStart(heap);
    ID3D12Device_CreateRenderTargetView(device, back, NULL, rtv);

    D3D12_HEAP_PROPERTIES props = {.Type = D3D12_HEAP_TYPE_READBACK};
    D3D12_RESOURCE_DESC buffer = {.Dimension = D3D12_RESOURCE_DIMENSION_BUFFER, .Width = 256,
        .Height = 1, .DepthOrArraySize = 1, .MipLevels = 1, .SampleDesc.Count = 1,
        .Layout = D3D12_TEXTURE_LAYOUT_ROW_MAJOR};
    CHECK(ID3D12Device_CreateCommittedResource(device, &props, D3D12_HEAP_FLAG_NONE, &buffer,
        D3D12_RESOURCE_STATE_COPY_DEST, NULL, &IID_ID3D12Resource, (void **)&readback));
    ID3D12CommandAllocator *allocator;
    ID3D12GraphicsCommandList *list;
    CHECK(ID3D12Device_CreateCommandAllocator(device, q.Type, &IID_ID3D12CommandAllocator, (void **)&allocator));
    CHECK(ID3D12Device_CreateCommandList(device, 0, q.Type, allocator, NULL,
                                         &IID_ID3D12GraphicsCommandList, (void **)&list));
    const float green[] = {0, 1, 0, 1};
    transition(list, back, D3D12_RESOURCE_STATE_PRESENT, D3D12_RESOURCE_STATE_RENDER_TARGET);
    ID3D12GraphicsCommandList_ClearRenderTargetView(list, rtv, green, 0, NULL);
    transition(list, back, D3D12_RESOURCE_STATE_RENDER_TARGET, D3D12_RESOURCE_STATE_COPY_SOURCE);
    D3D12_TEXTURE_COPY_LOCATION src = {.pResource = back, .Type = D3D12_TEXTURE_COPY_TYPE_SUBRESOURCE_INDEX};
    D3D12_TEXTURE_COPY_LOCATION dst = {.pResource = readback, .Type = D3D12_TEXTURE_COPY_TYPE_PLACED_FOOTPRINT};
    dst.PlacedFootprint.Footprint = (D3D12_SUBRESOURCE_FOOTPRINT){desc.BufferDesc.Format, 1, 1, 1, 256};
    const D3D12_BOX pixel = {0, 0, 0, 1, 1, 1};
    ID3D12GraphicsCommandList_CopyTextureRegion(list, &dst, 0, 0, 0, &src, &pixel);
    transition(list, back, D3D12_RESOURCE_STATE_COPY_SOURCE, D3D12_RESOURCE_STATE_PRESENT);
    CHECK(ID3D12GraphicsCommandList_Close(list));
    ID3D12CommandList *commands[] = {(ID3D12CommandList *)list};
    ID3D12CommandQueue_ExecuteCommandLists(queue, 1, commands);
    CHECK(IDXGISwapChain_Present(swap, 0, 0));
    ID3D12Fence *fence;
    CHECK(ID3D12Device_CreateFence(device, 0, D3D12_FENCE_FLAG_NONE, &IID_ID3D12Fence, (void **)&fence));
    HANDLE event = CreateEventA(NULL, FALSE, FALSE, NULL);
    if (!event) return 1;
    CHECK(ID3D12CommandQueue_Signal(queue, fence, 1));
    CHECK(ID3D12Fence_SetEventOnCompletion(fence, 1, event));
    if (WaitForSingleObject(event, 10000) != WAIT_OBJECT_0) return 1;
    void *data;
    CHECK(ID3D12Resource_Map(readback, 0, NULL, &data));
    int mismatch = memcmp(data, "\0\xff\0\xff", 4);
    ID3D12Resource_Unmap(readback, 0, NULL);
    CloseHandle(event);
    ID3D12Fence_Release(fence);
    ID3D12GraphicsCommandList_Release(list);
    ID3D12CommandAllocator_Release(allocator);
    ID3D12Resource_Release(readback);
    ID3D12DescriptorHeap_Release(heap);
    ID3D12Resource_Release(back);
    IDXGISwapChain_Release(swap);
    ID3D12CommandQueue_Release(queue);
    ID3D12Device_Release(device);
    if (mismatch) return 1;
    puts("D3D12 green pixel + present OK");
    return 0;
}

#endif

int main(void) {
    setvbuf(stdout, NULL, _IONBF, 0);
    HWND window = CreateWindowA("STATIC", "Cage Direct3D", WS_POPUP | WS_VISIBLE,
                                0, 0, 64, 64, NULL, NULL, NULL, NULL);
    if (!window) return 1;
    if (test9(window)) return 1;
#ifndef _WIN64
    DestroyWindow(window);
    return 0;
#else
    if (child32()) return 1;
    IDXGIFactory *factory;
    IDXGIAdapter *adapter;
    DXGI_ADAPTER_DESC info;
    CHECK(CreateDXGIFactory(&IID_IDXGIFactory, (void **)&factory));
    if (prefix_dll("dxgi.dll")) return 1;
    CHECK(IDXGIFactory_EnumAdapters(factory, 0, &adapter));
    CHECK(IDXGIAdapter_GetDesc(adapter, &info));
    printf("DXGI adapter: %ls\n", info.Description);
    DXGI_SWAP_CHAIN_DESC desc = {.BufferDesc = {.Width = 64, .Height = 64,
        .Format = DXGI_FORMAT_R8G8B8A8_UNORM}, .SampleDesc.Count = 1,
        .BufferUsage = DXGI_USAGE_RENDER_TARGET_OUTPUT, .BufferCount = 2,
        .OutputWindow = window, .Windowed = TRUE, .SwapEffect = DXGI_SWAP_EFFECT_FLIP_DISCARD};
    int failed = test11(adapter, desc);
    failed |= test12(factory, adapter, desc);
    DestroyWindow(window);
    IDXGIAdapter_Release(adapter);
    IDXGIFactory_Release(factory);
    return failed;
#endif
}
