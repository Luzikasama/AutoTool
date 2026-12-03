from PyInstaller.utils.hooks import collect_data_files, collect_submodules

# RapidOCR 1.2.x 按配置中的短模块名动态导入，且将自己的目录加入 sys.path。
# 原目录结构中的 Python 文件供短名导入；分析限定全名则可收齐其原生依赖。
datas = collect_data_files('rapidocr_onnxruntime', include_py_files=True,
                          excludes=['**/__pycache__/**'])
hiddenimports = collect_submodules('rapidocr_onnxruntime', on_error='raise')
