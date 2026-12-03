from PyInstaller.utils.hooks import copy_metadata

# Both packages derive their version from distribution metadata at import.
datas = copy_metadata('httpx2') + copy_metadata('httpcore2')
