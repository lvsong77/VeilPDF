"""PyInstaller 运行时钩子：打包后让程序找得到 PyMuPDF 的 DLL。"""
import os
import sys

if getattr(sys, "frozen", False):
    dll_dir = os.path.join(sys._MEIPASS, "pymupdf")
    if os.path.isdir(dll_dir):
        os.add_dll_directory(dll_dir)
