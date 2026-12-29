#!/usr/bin/env python3
"""启动小方头智能大脑：python run_brain.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from brain.main import main  # noqa: E402

if __name__ == "__main__":
    main()
