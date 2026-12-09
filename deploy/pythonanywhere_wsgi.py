"""WSGI entry point for PythonAnywhere.

On the "Web" tab, open the WSGI configuration file, delete everything in it,
paste this file's contents and press Save, then Reload. Nothing needs editing:
the project is found in the home folder of whichever account runs it.
"""
import os
import pwd
import sys

PROJECT = os.path.join(pwd.getpwuid(os.getuid()).pw_dir, "carbon-footprint-system")
sys.path.insert(0, os.path.join(PROJECT, "python"))

from app import app as application  # noqa: E402
