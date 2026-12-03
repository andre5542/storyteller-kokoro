#!/usr/bin/env bash
# Kokoro needs Python 3.10-3.12 (your system python is 3.14), so use uv to get 3.12.
set -e
sudo pacman -S --needed espeak-ng uv ffmpeg
uv venv --python 3.12 .venv
uv pip install --python .venv/bin/python kokoro soundfile ebooklib beautifulsoup4 numpy
# CPU torch is a smaller download; drop this line if you have a working GPU setup:
uv pip install --python .venv/bin/python torch --index-url https://download.pytorch.org/whl/cpu
