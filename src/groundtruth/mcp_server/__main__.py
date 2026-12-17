"""Serve the GroundTruth tools over stdio: `python -m groundtruth.mcp_server`."""

import sys

from ._server import main

if __name__ == "__main__":
    sys.exit(main())
