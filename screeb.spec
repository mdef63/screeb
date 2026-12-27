# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller: один оконный exe «Приёмник ссылок» (onefile, без консоли).

Сборка:
    .venv\\Scripts\\pyinstaller.exe --noconfirm --clean screeb.spec
Результат:
    dist\\Приёмник ссылок.exe  (+ dist\\config.yaml — шаблон настроек рядом)
"""
from importlib.util import find_spec
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).resolve()

# uiautomation загружает свои нативные DLL из своей папки bin/ (через
# os.path.dirname(__file__)), поэтому кладём их в сборку по тому же пути.
_uia_spec = find_spec("uiautomation")
if _uia_spec is None or not _uia_spec.submodule_search_locations:
    raise SystemExit("uiautomation не установлен в окружении сборки")
UIA_DIR = Path(next(iter(_uia_spec.submodule_search_locations)))
UIA_BIN = UIA_DIR / "bin"

binaries = []
for dll_name in (
    "UIAutomationClient_VC140_X64.dll",
    "UIAutomationClient_VC140_X86.dll",
):
    dll = UIA_BIN / dll_name
    if not dll.is_file():
        raise SystemExit(f"Не найден файл {dll}")
    binaries.append((str(dll), "uiautomation/bin"))

# config.yaml внутри сборки — шаблон, из которого при первом запуске в пустой
# папке создаётся config.yaml рядом с exe (существующий файл не трогается).
datas = [(str(ROOT / "config.yaml"), ".")]

hiddenimports = [
    # comtypes генерирует/подключает модули UIAutomation динамически; в exe их
    # нужно положить явно, иначе он пытается писать их во временную папку.
    "comtypes.gen",
    "comtypes.gen.UIAutomationClient",
    "comtypes.gen._944DE083_8FB8_45CF_BCB7_C477ACB2F897_0_1_0",
    "comtypes.gen._00020430_0000_0000_C000_000000000046_0_2_0",
    "comtypes.gen.stdole",
    # Окно настроек (tkinter) импортируется лениво из трея — включаем явно.
    "app.settings_ui",
    "tkinter",
    "tkinter.ttk",
    "tkinter.messagebox",
] + collect_submodules("pystray")

a = Analysis(
    ["run_screeb.py"],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "_pytest"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="Приёмник ссылок",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ROOT / "assets" / "app.ico"),
)
