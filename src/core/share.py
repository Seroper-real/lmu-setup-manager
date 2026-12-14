"""Version of the Dropbox share's layout/format.

Every package this app publishes lives under <dropbox.folder>/v<SHARE_VERSION>/ and
every client (MASTER, DUAL, SLAVE, manual upload, "clean Dropbox") only ever looks
inside that sub-folder. Bump it BY HAND when a change makes packages written by a
newer build unusable (or misleading) to an older one - a different path scheme,
metadata the installer must understand, ... - so the two generations never read
each other's files. Not derived from the app's release number on purpose: most
releases do not touch the share and must keep sharing one folder.

Kept out of core/version.py because the release workflow overwrites that file
with the git tag's version at build time.

Bumping starts a new, EMPTY folder: MASTER republishes everything on its next run
(a full, throttled TrackTitan fetch) and manually uploaded GO setups are not
carried over - copy them across in Dropbox if they are still needed.
"""

SHARE_VERSION: str = "3"
SHARE_SUBFOLDER: str = f"v{SHARE_VERSION}"
