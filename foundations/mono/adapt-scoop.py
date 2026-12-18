"""Adapt the pinned Scoop launcher to read its configuration from its own PE."""
from pathlib import Path
import sys


source = Path(sys.argv[1]).read_text()
start = source.index("fn shimPathFromModule(")
end = source.index("    // Decode every line", start)
source = source[:start] + r"""extern "kernel32" fn FindResourceW(?HMODULE, usize, usize) callconv(.winapi) ?HANDLE;
extern "kernel32" fn LoadResource(?HMODULE, HANDLE) callconv(.winapi) ?HANDLE;
extern "kernel32" fn LockResource(HANDLE) callconv(.winapi) ?[*]const u8;
extern "kernel32" fn SizeofResource(?HMODULE, HANDLE) callconv(.winapi) DWORD;

fn embeddedConfig() ?[]const u8 {
    const resource = FindResourceW(null, 103, 10) orelse return null;
    const size = SizeofResource(null, resource);
    if (size <= 2) return null;
    const loaded = LoadResource(null, resource) orelse return null;
    const data = LockResource(loaded) orelse return null;
    return data[0..size];
}

fn getShimInfo(allocator: std.mem.Allocator) !ShimInfo {
    var info = ShimInfo.init(allocator);
    const module_path = try getModulePath(allocator);
    const cur_dir = getDirectory(module_path);
    const file_buf = embeddedConfig() orelse {
        writeError("Cage shim: embedded configuration is missing.\n");
        return info;
    };
    const bytes_read = file_buf.len;

""" + source[end:]
start = source.index('                        writeError("\' in shim file')
end = source.index("                        return info;", start)
source = source[:start] + '                        writeError("\' in embedded configuration.\\n");\n' + source[end:]
source = source.replace("writeErrorUtf8(filename[0..shim_name_len]);", "writeErrorUtf8(module_path);")
source = source.replace("    if (try tryPrintVersion(allocator, user_args)) return 0;\n\n", "")
# Wine's headless cmd supplies redirected handles via GetStdHandle even
# when GetStartupInfo omits STARTF_USESTDHANDLES. Keep those handles for
# the child across CreateProcessW and CREATE_NO_WINDOW.
source = source.replace(
    "    if (replaced) si.dwFlags |= windows.STARTF_USESTDHANDLES;",
    "    if (replaced or si.hStdOutput != null or si.hStdError != null) si.dwFlags |= windows.STARTF_USESTDHANDLES;",
)
# The API name changed between upstream's Zig 0.17 snapshot and the pinned toolchain.
source = source.replace("std.ArrayListUnmanaged", "std.ArrayList")
Path("shim.zig").write_text(source)
