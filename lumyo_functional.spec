# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['functest_main.py'],
    pathex=[],
    binaries=[],
    datas=[('layout/*', 'layout/'), ('static/*', 'static/')],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['img_qual.py', 'goniometer.py', 's3_functest.py', 's3_helpers.py'],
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
    name='lumyo_functional',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
