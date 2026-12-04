# SPDX-License-Identifier: LicenseRef-vam-mcp-1.0
"""Marks `tests` as a real package.

Needed once a test module imported another (`tests.repo_files`, shared by the licence-header and
PowerShell-encoding gates): without it the same file is reachable as both `repo_files` and
`tests.repo_files`, and mypy refuses the ambiguity rather than guessing which one you meant.
"""
