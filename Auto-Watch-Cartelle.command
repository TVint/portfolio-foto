#!/bin/bash
cd "$(dirname "$0")"
/usr/bin/python3 build_manifest.py --watch
