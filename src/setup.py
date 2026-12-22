from re import search
from setuptools import setup
import setup_translate

pkg = 'Extensions.EPGTranslator'
with open('EPGTranslator/__init__.py', encoding='utf-8') as f:
    version = search(r'__version__ = "([^"]+)"', f.read()).group(1)  # The version is only kept there.

setup(name='enigma2-plugin-extensions-epgtranslator',
       version=version,
       description="Translate the EPG with Google Translate",
       package_dir={pkg: 'EPGTranslator'},
       packages=[pkg],
       package_data={pkg: ['*.png', '*.xml', 'locale/*/LC_MESSAGES/*.mo', 'README', 'LICENSE', 'LICENSE.GPLv2', 'pic/*.png', 'pic/buttons/*.png']},
       cmdclass=setup_translate.cmdclass,  # for translation
      )
