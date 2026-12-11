#!/usr/bin/env python3
"""Jalankan aplikasi web: python run_web.py"""
import os
import sys


def main():
    try:
        import uvicorn
    except ImportError:
        print("GAGAL: uvicorn belum terpasang. Jalankan: pip install -r requirements.txt")
        sys.exit(1)
    port = int(os.environ.get("VIDEOSOAL_PORT", "8899"))
    print(f"Buka http://127.0.0.1:{port}  (CTRL+C untuk berhenti)")
    uvicorn.run("app.main:app", host="127.0.0.1", port=port, reload=False, log_level="info")


if __name__ == "__main__":
    main()
