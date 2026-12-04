# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""``python -m vam_mcp`` -- start the hub. The work lives in :mod:`vam_mcp.runtime`.

It is also the release bundle's entry (`boot.py` runs this module from `app/<version>`), so it
first marks that version in use for this process: prune never deletes a version a live process
runs from (G-076, `vam_mcp.bundle.claim_in_use`). Outside a bundle that does nothing."""

from __future__ import annotations

import sys

from vam_mcp.runtime import main

if __name__ == "__main__":
    from vam_mcp.bundle import claim_in_use

    claim_in_use()
    sys.exit(main())
