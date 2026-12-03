# Construcción explícita: nunca recopilar backend/ completo como datos.
import os
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules, collect_data_files
from PyInstaller.utils.hooks import collect_dynamic_libs

raiz = Path(SPECPATH).parent
sys.path[:0] = [str(raiz), str(raiz / 'backend')]
estaticos = Path(os.environ['INVENTARIOS_STATIC_BUILD'])
datos = [(str(raiz / 'frontend/templates'), 'frontend/templates'),
         (str(raiz / 'frontend/static'), 'frontend/static'),
         (str(estaticos), 'backend/staticfiles'),
         (str(raiz / 'LEEME.txt'), 'LEEME.txt')]
datos += collect_data_files('tzdata') + collect_data_files('reportlab') + collect_data_files('webview')
datos += collect_data_files('sqlcipher3') + collect_data_files('argon2')
binarios = collect_dynamic_libs('sqlcipher3') + collect_dynamic_libs('cryptography')
ocultos = collect_submodules('apps') + collect_submodules('config') + collect_submodules('desktop')
ocultos = [m for m in ocultos if '.tests' not in m]
ocultos += ['django.db.backends.sqlite3', 'django.contrib.sessions.backends.db', 'webview.platforms.winforms',
            'cryptography.hazmat.primitives.asymmetric.ed25519']
ocultos += ['sqlcipher3', 'sqlcipher3._sqlite3', 'argon2.low_level',
            '_argon2_cffi_bindings', '_argon2_cffi_bindings._ffi',
            'desktop.sqlcipher_backend.base']
ocultos += ['whitenoise.middleware', 'django.template.backends.django',
            'django.contrib.auth.backends', 'django.contrib.auth.password_validation',
            'django.contrib.messages.storage.fallback', 'django.contrib.sessions.serializers']
a = Analysis([str(raiz / 'desktop/launcher.py')], pathex=[str(raiz), str(raiz / 'backend')],
             binaries=binarios, datas=datos, hiddenimports=ocultos,
             excludes=['pytest', 'tkinter.test', 'django.test'])
# PyInstaller's Django hook collect_all('django') also copies django/test as
# data files, bypassing module excludes. They are test tooling, not runtime.
a.datas = [entry for entry in a.datas
           if not entry[0].replace('\\', '/').casefold().startswith('django/test/')]
pyz = PYZ(a.pure)
# Keep a console for portable B2 credentials and first-use owner code.
# It remains attached while the graphical application is active.
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='SistemaInventarios', console=True)
coll = COLLECT(exe, a.binaries, a.datas, name='SistemaInventarios')
