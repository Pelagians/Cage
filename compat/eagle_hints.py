# SPDX-License-Identifier: GPL-3.0-only
# Copyright 2026 mirkobrombin <brombin94@gmail.com>
# Adapted from bottles/backend/managers/eagle.py and eagle.yar at
# bottlesdevs/Bottles@c8bd80504492d8b1c8707fd10ab2afb9de5961d8.
# Cage modifications (2026): headless subset, bounded evidence, no automatic
# dependency selection and no dependency on YARA or the Intel database.

IMPORT_HINTS = {
    "d3dx9_43.dll": ("D3DX9", "Graphics"), "d3dx11_43.dll": ("D3DX11", "Graphics"),
    "xaudio2_7.dll": ("XAudio 2.7", "Audio"), "xaudio2_9.dll": ("XAudio 2.9", "Audio"),
    "x3daudio1_7.dll": ("X3DAudio", "Audio"),
    "mscoree.dll": (".NET Framework", "Runtimes"),
    "clr.dll": (".NET CLR", "Runtimes"),
    "hostfxr.dll": (".NET Core/5+", "Runtimes"),
    "coreclr.dll": (".NET Core CLR", "Runtimes"),
    "msvcp100.dll": ("VC++ 2010", "Runtimes"), "msvcr100.dll": ("VC++ 2010", "Runtimes"),
    "msvcp110.dll": ("VC++ 2012", "Runtimes"), "msvcr110.dll": ("VC++ 2012", "Runtimes"),
    "msvcp120.dll": ("VC++ 2013", "Runtimes"), "msvcr120.dll": ("VC++ 2013", "Runtimes"),
    "msvcp140.dll": ("VC++ 2015-22", "Runtimes"), "vcruntime140.dll": ("VC++ 2015-22", "Runtimes"),
    "vcruntime140_1.dll": ("VC++ 2015-22", "Runtimes"),
    "ucrtbase.dll": ("UCRT", "Runtimes"),
    "mono-2.0-bdwgc.dll": ("Mono", "Runtimes"),
    "xinput1_3.dll": ("XInput 1.3", "Input"), "xinput1_4.dll": ("XInput 1.4", "Input"),
}

# Translated from the Unity_Mono, Unity_IL2CPP, Unreal_Engine and Godot_Engine rules.
ENGINE_RULES = (
    ("Unity Mono", 1, (b"mono-2.0-bdwgc.dll", b"Assembly-CSharp.dll", b"\\Managed\\")),
    ("Unity IL2CPP", 1, (b"GameAssembly.dll", b"il2cpp", b"global-metadata.dat")),
    ("Unreal", 2, (b"UE4-", b"UE5-", b"UnrealCEFSubProcess", b"Engine\\Binaries", b"UnrealGame", b".uproject")),
    ("Godot", 2, (b"GODOT", b"project.godot", b"GodotSharp", b".pck", b"GDScript")),
)


def engine_hints(data):
    scanned = data[:2 * 1024**2].lower()
    return [{'label': name, 'matchingStrings': [match.decode('ascii') for match in matches]}
            for name, threshold, markers in ENGINE_RULES
            if len(matches := [marker for marker in markers if marker.lower() in scanned]) >= threshold]
