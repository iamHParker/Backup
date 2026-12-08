"""
version.py - the single place the program's version number is kept.

The number follows "semantic versioning":  MAJOR.MINOR.PATCH
  MAJOR  changes when the program's behaviour changes in a way you must
         re-learn (for example, a different rule for which copy wins).
  MINOR  changes when features or safety checks are added.
  PATCH  changes for bug fixes only.

The version is shown in the window title, in the About box, at the top of
every log file and in crash.log, so any log you send identifies exactly
which build produced it.  Change it here (and add a line to CHANGELOG.md)
whenever a new build is handed out.
"""

__version__ = "1.3.0"

# While this is False the window shows an "UNDER CONSTRUCTION" banner and every
# log says the build has not been field-tested.  Set it to True only after the
# program has been tested on real (copied) data on both Windows and Mint.
FIELD_TESTED = False
