"""Entry point for the stand-alone Windows app (PyInstaller): opens the BCI Bridge window."""
import sys

from bci_bridge.cli import main

sys.exit(main())
