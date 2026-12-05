"""Second half of setup.cmd: download the speech model and create the desktop and Start menu shortcuts."""
import os
import subprocess
import sys

from .config import APP_ID, ROOT
from .pipeline import ensure_model

# WScript.Shell can't write the AppUserModelID, so that one property goes through the shell's property store.
SHORTCUTS = r"""
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
[StructLayout(LayoutKind.Sequential, Pack = 4)]
public struct PropKey { public Guid Format; public uint Id; }
[StructLayout(LayoutKind.Sequential)]
public struct PropVar { public ushort Type, R1, R2, R3; public IntPtr Value, Unused; }
[ComImport, Guid("886D8EEB-8CF2-4446-8D02-CDBA1DBDCF99"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
public interface IPropStore {
    void GetCount(out uint count);
    void GetAt(uint index, out PropKey key);
    void GetValue(ref PropKey key, out PropVar value);
    void SetValue(ref PropKey key, ref PropVar value);
    void Commit();
}
public static class LinkAppId {
    [DllImport("shell32.dll", CharSet = CharSet.Unicode, PreserveSig = false)]
    static extern void SHGetPropertyStoreFromParsingName(string path, IntPtr ctx, int flags, ref Guid iid, out IPropStore store);
    public static void Set(string path, string id) {
        var iid = typeof(IPropStore).GUID;
        IPropStore store;
        SHGetPropertyStoreFromParsingName(path, IntPtr.Zero, 2, ref iid, out store);
        var key = new PropKey { Format = new Guid("9F4C2855-9F79-4B39-A8D0-E1D42DE1D5F3"), Id = 5 };
        var value = new PropVar { Type = 31, Value = Marshal.StringToCoTaskMemUni(id) };
        try { store.SetValue(ref key, ref value); store.Commit(); }
        finally { Marshal.FreeCoTaskMem(value.Value); Marshal.ReleaseComObject(store); }
    }
}
'@
foreach ($folder in 'Desktop', 'Programs') {
    $path = Join-Path ([Environment]::GetFolderPath($folder)) '강의 노트.lnk'
    $link = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
    $link.TargetPath = $env:LN_PYTHONW
    $link.Arguments = '-m app.gui'
    $link.WorkingDirectory = $env:LN_ROOT
    $link.Save()
    [LinkAppId]::Set($path, $env:LN_APP_ID)
}
"""


def create_shortcuts():
    pythonw = sys.executable.replace("python.exe", "pythonw.exe")
    env = {**os.environ, "LN_PYTHONW": pythonw, "LN_ROOT": str(ROOT), "LN_APP_ID": APP_ID}
    subprocess.run(["powershell", "-NoProfile", "-Command", SHORTCUTS], check=True, env=env)


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    ensure_model(print)
    create_shortcuts()
    print("설치 완료: 바탕화면이나 시작 메뉴의 '강의 노트'를 실행하세요.")


if __name__ == "__main__":
    main()
