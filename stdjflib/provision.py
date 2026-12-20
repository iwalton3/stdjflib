"""Point a Jellyfin server at a built library and give it test accounts.

The libraries are created with internet metadata genuinely switched off, and
that turns out to need care — see `library_options`. The accounts exist to
make the client-side permission paths reachable without hand-clicking through
the dashboard every time you reset a server.
"""

from __future__ import annotations

import json
import os
import secrets
import time
import urllib.parse

from . import boxsets, config, livetv
from .jfapi import OPTIMIZE_TASK, ApiError, Jellyfin


def _say(msg: str = "") -> None:
    """Flushed, because stderr is not buffered and stdout is when piped.

    Without this an error prints above the progress line that explains what
    was being attempted, and the log reads as though the failure happened
    somewhere it did not.
    """
    print(msg, flush=True)

# Every item type Jellyfin will look for a remote provider for. A TypeOptions
# entry has to exist for each one, because the check is "is there a TypeOptions
# for this library" and not "is this type listed".
ITEM_TYPES = (
    "Movie", "Series", "Season", "Episode", "MusicVideo", "Video",
    "MusicAlbum", "MusicArtist", "Audio", "AudioBook",
    "Book", "BoxSet", "Photo", "PhotoAlbum", "Trailer",
)

DEFAULT_PASSWORD = "stdjflib"

# The administrator's password is never a constant. An admin can install a
# plugin, which is code execution on the host, and Jellyfin sends
# `Access-Control-Allow-Origin: *` and checks no Host header — so a known one
# lets any web page in a browser on this machine, DNS rebinding included,
# sign in and do it. Binding to loopback does not stop that; a secret does.
GENERATED = "(generated per server)"


def admin_password_file(state: str) -> str:
    """Inside the server's state, so `--fresh` replaces it with the database."""
    return os.path.join(state, "admin-password")


def load_admin_password(path: str) -> str:
    """The saved password, or a new one saved before anything uses it."""
    try:
        with open(path, encoding="utf-8") as fh:
            saved = fh.read().strip()
        if saved:
            return saved
    except FileNotFoundError:
        pass
    password = secrets.token_urlsafe(18)
    save_admin_password(path, password)
    return password


def save_admin_password(path: str, password: str) -> None:
    _write_private(path, password + "\n")


def _write_private(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    # O_CREAT's mode applies only to a new file; an older one keeps its own.
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)


def publish_connection(url: str, admin_password: str) -> str | None:
    """Write how to sign in to a server on this machine; return the path.

    None for any other host: the file is keyed by port, and a remote server
    sharing a local one's port would overwrite the wrong entry.
    """
    parts = urllib.parse.urlsplit(url)
    if parts.hostname not in ("127.0.0.1", "localhost", "::1") or not parts.port:
        return None
    path = config.connection_file(parts.port)
    _write_private(path, json.dumps({
        "server": url,
        "admin": ACCOUNTS[0]["name"],
        "admin_password": admin_password,
        "password": DEFAULT_PASSWORD,
        "no_password": [a["name"] for a in ACCOUNTS if a["password"] is None],
    }, indent=2))
    return path


def sign_in_admin(jf: Jellyfin, admin: str, password: str, say=_say) -> None:
    """Sign in, replacing the old fixed password on a server that still has it.

    A state directory set up before passwords were generated has
    `DEFAULT_PASSWORD` on its admin, and would otherwise either fail here or
    be left signable-into by anyone who has read this file.
    """
    try:
        jf.login(admin, password)
        return
    except ApiError as exc:
        if exc.status != 401 or password == DEFAULT_PASSWORD:
            raise
    try:
        jf.login(admin, DEFAULT_PASSWORD)
    except ApiError as exc:
        if exc.status != 401:
            raise
        raise RuntimeError(
            f"cannot sign in as {admin}: the server has neither its saved "
            f"password nor the old fixed one. It was set up some other way — "
            f"pass --admin-password, or --fresh for a new server.") from None
    jf.change_own_password(DEFAULT_PASSWORD, password)
    jf.login(admin, password)
    say(f"  replaced {admin}'s old fixed password with a generated one")

# Every provider that talks to the internet, as the server names them (which is
# not what it names the plugins — the "TMDb" plugin registers "TheMovieDb").
# Enumerated from a live server via /Libraries/AvailableOptions; everything else
# it offers is a local extractor that reads the file itself and should stay on.
REMOTE_PROVIDERS = [
    "TheMovieDb",
    "The Open Movie Database",
    "MusicBrainz",
    "TheAudioDB",
]

# `ImageFetchers` is not only the internet's list. `ProviderManager.
# CanRefreshImages` returns early for an `ILocalImageProvider` and *nothing
# else*, so an `IDynamicImageProvider` — one that derives a picture from the
# file itself, with no network anywhere — is gated by the same empty array
# that keeps the remote art off. Emptying it for every type therefore switches
# off a cover extractor as surely as it switches off TMDB.
#
# For most types that is the right answer: this library ships its own drawn
# artwork, and an embedded thumbnail winning over it would be a fixture
# quietly replaced. Books are the exception and it is not a preference — a
# book's cover *is* the extractor's output, there is no NFO to put one in
# (`MediaBrowser.XbmcMetadata` has no Book parser at all), and the comic
# fixtures exist precisely to test which entry of an archive gets picked. With
# these off, every book in the library comes back with no artwork and the
# whole of that case is unreachable.
#
# Both names are read out of the providers. Neither reaches the network:
# `ComicImageProvider` opens the archive, `EpubImageProvider` reads the OPF.
# They do not exist before 12.0, and a name nothing matches is simply inert.
LOCAL_IMAGE_EXTRACTORS = {
    "Book": ["Comic Book Archive Cover Extractor", "EPUB Metadata"],
}

# Types the server keeps global metadata options for. Wider than ITEM_TYPES on
# purpose: this list is the fallback that catches anything whose library
# options come back null.
SERVER_METADATA_TYPES = (
    "Movie", "Series", "Season", "Episode", "MusicVideo", "Video",
    "MusicAlbum", "MusicArtist", "Audio", "AudioBook", "Book", "BoxSet",
    "Photo", "PhotoAlbum", "Trailer",
)

# The accounts. Each one exists to make a specific client path reachable:
# not "some users", but "the states a client has to render correctly".
ACCOUNTS = [
    {
        "name": "qa-admin",
        "password": GENERATED,
        "why": ("Administrator, created by the first-run wizard. Everything "
                "allowed: dashboard, scheduled tasks, library management, "
                "recordings, deletion."),
        # Every management permission, because an administrator that cannot
        # administer is a trap rather than a fixture. The wizard makes this
        # account an admin and nothing more: `IsAdministrator` is its own
        # permission and gates none of the others, and there is no bypass
        # anywhere — UserPermissionHandler asks HasPermission and stops. So
        # without these, qa-admin could not delete an item, manage a
        # collection or schedule a recording.
        #
        # This policy IS applied, unlike every previous version of this entry,
        # which declared four of these and had them silently dropped. Safe
        # because it only ever grants: UpdatePolicyAsync writes permissions
        # and revokes no session, so the one thing that could lock the
        # provisioner out mid-run is a policy that takes rights away or sets
        # IsDisabled. Keep it a superset. The guard below re-authenticates
        # anyway if the session does not survive.
        "policy": {"IsAdministrator": True,
                   "EnableContentDeletion": True,
                   "EnableCollectionManagement": True,
                   "EnableSubtitleManagement": True,
                   "EnableLyricManagement": True,
                   "EnableLiveTvManagement": True,
                   "EnableRemoteControlOfOtherUsers": True,
                   "EnableMediaConversion": True},
    },
    {
        "name": "qa-user",
        "password": DEFAULT_PASSWORD,
        "why": ("An ordinary user with everything a non-admin can have. The "
                "control, and the non-admin that can manage recordings."),
        # "Everything allowed" has to include these or it is not the control.
        # Both are permissions a *newly created* user does not get and no
        # administrator bypasses, so without them the surface they gate is
        # unreachable for every account on the server and a client has nothing
        # to test against. Every other account still lacks them, which is the
        # other state a client has to render.
        #
        # EnableLiveTvManagement is a third Live TV permission, separate from
        # EnableLiveTvAccess; without it nobody could schedule a recording.
        # EnableCollectionManagement gates POST /Collections, PUT and DELETE
        # on its items: without it no non-admin could create a collection or
        # add anything to one, and 403 was the only answer this library could
        # produce for the whole editing path.
        "policy": {"EnableLiveTvManagement": True,
                   "EnableCollectionManagement": True},
    },
    {
        "name": "qa-nopassword",
        "password": None,
        "why": ("No password at all — common in home setups, and a login flow "
                "that assumes a password field is filled breaks here."),
        "policy": {},
    },
    {
        "name": "qa-restricted",
        "password": DEFAULT_PASSWORD,
        "why": ("Can see only the Movies and Shows libraries. Everything else "
                "must be absent from the home screen, not merely unplayable."),
        "policy": {"EnableAllFolders": False},
        "folders": ("Movies", "Shows"),
    },
    {
        "name": "qa-notranscode",
        "password": DEFAULT_PASSWORD,
        "why": ("Transcoding and remuxing both refused. Anything that cannot "
                "direct play must fail with a clear message rather than "
                "spinning — this is the account that finds the spinner."),
        "policy": {"EnableVideoPlaybackTranscoding": False,
                   "EnableAudioPlaybackTranscoding": False,
                   "EnablePlaybackRemuxing": False,
                   "EnableSyncTranscoding": False},
    },
    {
        "name": "qa-nodownload",
        "password": DEFAULT_PASSWORD,
        "why": ("Downloading and sync refused. The client's offline/download "
                "features must be hidden or refused, not offered and then "
                "failing."),
        "policy": {"EnableContentDownloading": False,
                   "EnableSyncTranscoding": False},
    },
    {
        "name": "qa-noplayback",
        "password": DEFAULT_PASSWORD,
        "why": ("Can browse but not play anything. Separates 'can list' from "
                "'can play' — clients routinely conflate the two."),
        "policy": {"EnableMediaPlayback": False},
    },
    {
        "name": "qa-kid",
        "password": DEFAULT_PASSWORD,
        "why": ("Parental rating capped and unrated items blocked, so most of "
                "the library is invisible. Exercises empty rows and empty "
                "libraries, which is where 'no items' rendering gets tested."),
        "policy": {"MaxParentalRating": 7,
                   "BlockUnratedItems": ["Movie", "Series", "Music", "Book",
                                         "Other"],
                   "EnableLiveTvAccess": False},
    },
    {
        "name": "qa-nosyncplay",
        "password": DEFAULT_PASSWORD,
        "why": "SyncPlay refused, so the client's SyncPlay entry points must go.",
        "policy": {"SyncPlayAccess": "None"},
    },
    {
        "name": "qa-onesession",
        "password": DEFAULT_PASSWORD,
        "why": ("One active session allowed. Logging in twice must evict the "
                "first, which a client has to notice and handle."),
        "policy": {"MaxActiveSessions": 1},
    },
    {
        "name": "qa-hidden",
        "password": DEFAULT_PASSWORD,
        "why": ("Hidden from the login list, but can still sign in by name. "
                "A client that only offers the public user list cannot reach "
                "this account at all."),
        "policy": {"IsHidden": True},
    },
    {
        "name": "qa-showmissing",
        "password": DEFAULT_PASSWORD,
        "why": ("Shows missing and unaired episodes. `DisplayMissingEpisodes` "
                "is a per-user setting, off by default and off for every "
                "other account, and the server applies it to season "
                "listings: this is the only account that sees the "
                "`--missing-episodes` fixture where a client lists a season."),
        "policy": {},
        # Configuration, not policy: a user preference, set through its own
        # endpoint (see _apply_configuration).
        "configuration": {"DisplayMissingEpisodes": True},
    },
    {
        "name": "qa-disabled",
        "password": DEFAULT_PASSWORD,
        "why": ("Disabled. Authentication must fail cleanly with a message, "
                "not hang or land the client in a half-signed-in state."),
        "policy": {"IsDisabled": True},
    },
]


def _apply_configuration(jf: Jellyfin, user_id: str, wanted: dict) -> None:
    """Set some of a user's configuration, keeping the rest.

    Read, merge, write back: `UserManager.UpdateConfigurationAsync` assigns
    EVERY field from the object it is given, so posting only the keys we
    want would reset the user's audio and subtitle preferences, ordered
    views and the rest to their defaults.
    """
    current = dict((jf.get(f"/Users/{user_id}") or {}).get("Configuration")
                   or {})
    current.update(wanted)
    jf.set_user_config(user_id, current)


def library_options(*, chapter_images: bool = False,
                    trickplay: bool = False,
                    auto_collection: bool = False) -> dict:
    """Library options with internet metadata genuinely off.

    The obvious switch does not work. `LibraryOptions.EnableInternetProviders`
    exists in the DTO and is referenced nowhere else in the server — setting it
    false changes nothing at all.

    What actually gates a remote provider is
    `BaseItemManager.IsMetadataFetcherEnabled`, which reads:

        if (libraryTypeOptions is not null)
            return libraryTypeOptions.MetadataFetchers.Contains(name);

    So a `TypeOptions` whose `MetadataFetchers` is an *empty array* refuses
    every remote fetcher for that type — and because the branch turns on
    "is there a TypeOptions at all", a type with no entry silently falls back
    to the server-wide defaults, which have the internet providers on. Hence
    an entry per type in `ITEM_TYPES`.

    Local providers are unaffected: `CanRefreshMetadata` returns true for
    anything that is not an `IRemoteMetadataProvider` before it ever reaches
    that check, so the NFO reader still runs. Which is the whole point — the
    metadata has to come from the NFOs and nowhere else.
    """
    return {
        "Enabled": True,
        "EnablePhotos": True,
        "EnableRealtimeMonitor": False,   # nothing changes under us; save the watches
        "EnableChapterImageExtraction": chapter_images,
        "ExtractChapterImagesDuringLibraryScan": chapter_images,
        "EnableTrickplayImageExtraction": trickplay,
        "ExtractTrickplayImagesDuringLibraryScan": trickplay,
        "EnableLUFSScan": False,
        "SaveLocalMetadata": False,       # read our NFOs, do not rewrite them
        "EnableInternetProviders": False,  # vestigial; set for honesty, not effect
        "EnableAutomaticSeriesGrouping": False,
        # The path conventions are what is under test, so filenames must win
        # over whatever a muxer happened to write into the container.
        "EnableEmbeddedTitles": False,
        "EnableEmbeddedExtrasTitles": False,
        "EnableEmbeddedEpisodeInfos": False,
        "AutomaticRefreshIntervalDays": 0,
        "PreferredMetadataLanguage": "en",
        "MetadataCountryCode": "US",
        "SeasonZeroDisplayName": "Specials",
        "MetadataSavers": [],
        "DisabledLocalMetadataReaders": [],
        "LocalMetadataReaderOrder": ["Nfo"],
        "DisabledSubtitleFetchers": [],
        "SubtitleFetcherOrder": [],
        "SkipSubtitlesIfEmbeddedSubtitlesPresent": False,
        "SkipSubtitlesIfAudioTrackMatches": False,
        "SubtitleDownloadLanguages": [],
        "RequirePerfectSubtitleMatch": True,
        "SaveSubtitlesWithMedia": False,
        # `CollectionPostScanTask` skips every library where this is false —
        # it is the first thing the task tests — so a `<set>` in an NFO does
        # nothing but set `Movie.CollectionName` unless a library asks for it.
        # Exactly one does: `config.AUTO_COLLECTION_LIBRARY`. The codec matrix
        # has carried a `<set>` per codec group since the first commit, and
        # switching this on there would turn it into eight box sets built in
        # the server's data directory, which is a different fixture wearing
        # the matrix's clothes.
        #
        # What the task creates does not land in the library it read from. It
        # goes through `CreateCollectionAsync` into `<data>/collections`,
        # under a `boxsets` library the server adds for itself and calls
        # "Collections" — which is why ours is called "Box Sets".
        "AutomaticallyAddToCollection": auto_collection,
        "AllowEmbeddedSubtitles": "AllowAll",
        "TypeOptions": [
            {"Type": item_type,
             "MetadataFetchers": [], "MetadataFetcherOrder": [],
             "ImageFetchers": LOCAL_IMAGE_EXTRACTORS.get(item_type, []),
             "ImageFetcherOrder": LOCAL_IMAGE_EXTRACTORS.get(item_type, []),
             "ImageOptions": []}
            for item_type in ITEM_TYPES
        ],
    }


#: How long to wait for a queued metadata refresh to put a collection's
#: members back. Generous: the refresh is one library of a few folders, but
#: it queues behind whatever else the server is doing after a full scan.
REFRESH_TIMEOUT = 180


def refresh_disk_collections(jf: Jellyfin, say=print) -> int:
    """Re-read every `collection.xml` now that the films exist.

    **Libraries are scanned in the order they were added, which is
    alphabetical, so `Box Sets/` is read before `Movies/`.** At that moment
    none of its members are in the database, every relative path resolves to
    nothing, and on 12.0 a linked child that does not resolve is gone —
    `LinkedChildEntity.ChildId` is a non-nullable Guid and a path has nowhere
    to survive. So a first scan leaves every on-disk collection **empty**,
    and nothing says so: the collection resolves, is named, draws its
    artwork, and holds nothing.

    This is the pass `boxsets.py` describes and that nothing was doing. One
    `FullRefresh` per boxsets library, after the scan, finds the movies and
    writes the links. `FullRefresh` rather than the default because
    `BaseXmlProvider.HasChanged` compares the file's mtime against
    `item.DateLastSaved` and would skip a file that has not changed — and
    none of them have; what changed is the rest of the library.

    It is also why `collection.xml` is the one metadata file here that does
    not set `lockdata`: `RefreshMetadata` returns at `if (item.IsLocked)`
    before the local providers run, so a locked collection could never be
    re-read and this pass would do nothing.

    The refresh is asynchronous — `POST /Items/{id}/Refresh` answers 204 and
    queues the work — so this **waits for the members to appear** rather than
    returning on the accepted request. An unverified refresh leaves exactly
    the silent-empty state it is here to prevent, one race away.

    Returns how many collections came back with members. Best-effort: a
    library that will not refresh is worth a line, not a failed provision.
    """
    libraries = [folder for folder in jf.virtual_folders()
                 if (folder.get("CollectionType") or "") == "boxsets"]
    if not libraries:
        return 0
    say("Re-reading the on-disk collections (the films exist now)")
    for folder in libraries:
        item_id = folder.get("ItemId") or folder.get("Id")
        if not item_id:
            say(f"  ! {folder.get('Name')} has no item id to refresh")
            continue
        try:
            jf.refresh_item(item_id)
        except Exception as exc:                    # noqa: BLE001
            say(f"  ! {folder.get('Name')}: {exc}")

    # Lazily, and from `libraries`: the fixture list lives with the rest of
    # the library definitions, and provision has no other reason to import
    # the build side.
    from . import libraries

    expected = {spec["title"] for spec in libraries.BOX_SETS}
    user_id = (jf.get("/Users/Me") or {}).get("Id")
    if not user_id or not expected:
        return 0
    filled: dict[str, int] = {}
    deadline = time.time() + REFRESH_TIMEOUT
    while time.time() < deadline:
        for box in jf.box_sets(user_id):
            name = box.get("Name")
            if name not in expected or name in filled:
                continue
            found = jf.get("/Items", params={"userId": user_id,
                                             "parentId": box["Id"]}) or {}
            if found.get("TotalRecordCount"):
                filled[name] = found["TotalRecordCount"]
        if len(filled) >= len(expected):
            break
        time.sleep(2)
    for name in sorted(expected):
        count = filled.get(name)
        say(f"  + {name} ({count} members)" if count
            else f"  ! {name} is still empty — it will read as a collection "
                 f"that was built that way")
    return len(filled)


def apply_folder_overviews(jf: Jellyfin, server_root: str,
                           say=print) -> int:
    """Give the folders that need one a description, after the scan.

    **Nothing on disk can do this.** `BaseNfoProvider<T>` is subclassed for
    eight item types and `Folder` is not one of them, and
    `MediaBrowser.LocalMetadata` reads only `collection.xml` and
    `playlist.xml` — so a `folder.nfo` or an `album.nfo` beside a rip's parts
    is read by nobody. Measured against 12.0: both left the folder's Overview
    null, which is why none is shipped. `libraries.folder_overviews` carries
    the reasoning and `recipes.py` the strings.

    What it buys is a rule a client has and could not otherwise be given
    anything to implement: an audiobook's description lives in the *files*,
    so a folder-level one has to **win** over the parts' — and until there is
    a folder with one, "the folder's if it has one, otherwise the first
    part's" and "always the first part's" behave identically.

    Idempotent, and verified rather than assumed: `set_overview` reads the
    value back, because a write that silently did nothing looks exactly like
    a fixture that was never there. Runs on every provision, including
    against a server that has already been set up, since this lives in the
    database and not in the library.
    """
    from . import libraries

    wanted = libraries.folder_overviews()
    if not wanted:
        return 0
    user_id = (jf.get("/Users/Me") or {}).get("Id")
    if not user_id:
        say("  ! not signed in; no folder descriptions applied")
        return 0
    say("Folder descriptions (the API is the only route to one)")
    done = 0
    for relative, text in wanted:
        path = os.path.join(server_root, relative)
        item_id = jf.item_id_at(path, user_id)
        if not item_id:
            say(f"  ! nothing resolved at {relative}")
            continue
        try:
            ok = jf.set_overview(item_id, text)
        except ApiError as exc:
            say(f"  ! {relative}: {exc}")
            continue
        if ok:
            done += 1
            say(f"  + {relative}")
        else:
            say(f"  ! {relative}: the description did not stick")
    return done


def apply_season_overviews(jf: Jellyfin, say=print) -> int:
    """Give every season without a description one, after the scan.

    **The NFO cannot reach all of them.** `libraries._season_nfo` writes one
    into every season *folder*, which is the right source for a fresh scan --
    but a flat or absolutely-numbered show has no season folder at all, and
    Jellyfin synthesises its season from the episode filenames. There is
    nowhere to put a file for those, so the API is the only route, exactly as
    it is for a `Folder` (see :func:`apply_folder_overviews`).

    It is also the only route to a server that has **already scanned** the
    library: `lockdata` locks the NFO out on a re-scan, so adding the files
    changes nothing for an existing state and everything for a fresh one.

    Only where the Overview is empty, so a season that got one from its NFO
    keeps the file's wording and this does not become a second source of
    truth for the same field. Verified rather than assumed, like its sibling:
    `set_overview` reads the value back.
    """
    user_id = (jf.get("/Users/Me") or {}).get("Id")
    if not user_id:
        say("  ! not signed in; no season descriptions applied")
        return 0
    result = jf.get("/Items", params={
        "userId": user_id, "recursive": "true",
        "includeItemTypes": "Season", "fields": "Overview",
    }) or {}
    seasons = result.get("Items") or []
    missing = [s for s in seasons if not (s.get("Overview") or "").strip()]
    if not seasons:
        say("  ! no seasons found; none described")
        return 0
    if not missing:
        return 0
    say("Season descriptions (%d of %d had none)" % (len(missing),
                                                    len(seasons)))
    done = 0
    for season in missing:
        name = season.get("Name") or "Season"
        series = season.get("SeriesName") or "this show"
        text = f"{name} of {series}."
        try:
            ok = jf.set_overview(season["Id"], text)
        except ApiError as exc:
            say(f"  ! {series} / {name}: {exc}")
            continue
        if ok:
            done += 1
            say(f"  + {series} / {name}")
        else:
            say(f"  ! {series} / {name}: the description did not stick")
    return done


def create_api_collections(jf: Jellyfin, root: str, server_root: str,
                           say=print) -> dict:
    """Create the collections that cannot be built on disk.

    A `collection.xml` is parsed into the item and never written to the
    `LinkedChildren` table, so its membership is in memory only: correct on a
    freshly scanned server, gone after a restart, and reported as
    `ChildCount: 0` throughout. `POST /Collections` is the route that
    persists, and it is also what a client's own "new collection" button
    calls. Both are shipped; `boxsets.py` has the table and the measurement.

    Members are named by manifest key and resolved to item ids here, because
    an id is the only thing this endpoint takes and ids are not knowable at
    build time. The path handed to the server is translated to `server_root`
    first — inside a container the library is at `/media`, and looking up a
    host path there finds nothing and would build an empty collection without
    saying so.

    Idempotent: a collection whose name is already on the server is left
    alone, so a second `provision` against a live server does not duplicate
    them.
    """
    items = {}
    try:
        with open(os.path.join(root, config.MANIFEST), encoding="utf-8") as fh:
            for item in json.load(fh).get("items", []):
                if "key" in item:
                    # A multi-version item's path is its primary version's
                    # file, which is not the folder the build recorded.
                    items[item["key"]] = item.get("primary") or item["path"]
    except (OSError, ValueError):
        say("  ! no manifest to read collection members from")
        return {}

    user_id = (jf.get("/Users/Me") or {}).get("Id")
    if not user_id:
        say("  ! could not identify the current user")
        return {}

    existing = {b["Name"] for b in jf.box_sets(user_id)}
    made = {}
    for spec in boxsets.API_COLLECTIONS:
        if spec["name"] in existing:
            say(f"  = {spec['name']} (already there)")
            continue

        ids, missing = [], []
        for key in spec["members"]:
            built = items.get(key)
            if not built:
                missing.append(key)
                continue
            server_path = os.path.join(
                server_root, os.path.relpath(built, os.path.abspath(root)))
            item_id = jf.item_id_at(server_path, user_id)
            if item_id:
                ids.append(item_id)
            else:
                missing.append(key)

        if missing:
            # Named rather than passed over. A collection quietly short a
            # member looks exactly like one that was meant to be that size.
            say(f"  ! {spec['name']}: no item found for "
                f"{', '.join(sorted(missing))}")
        if not ids:
            continue

        collection_id = jf.create_collection(spec["name"], ids)
        if collection_id:
            made[spec["key"]] = collection_id
            say(f"  + {spec['name']} ({len(ids)} members)")
    return made


def set_published_address(jf: Jellyfin, url: str | None) -> None:
    """What `/System/Info/Public` reports as `LocalAddress`: ``url`` for every
    client, or (None) the server's own guess again.

    Through `PublishedServerUriBySubnet` with the subnet `all`. Measured on
    12.2 and 10.11.11: it takes effect at once, no restart. Cleared when not
    given, because the setting lives in the server's state and outlives the
    run that asked for it.
    """
    network = jf.get("/System/Configuration/network") or {}
    network["PublishedServerUriBySubnet"] = [f"all={url}"] if url else []
    jf.post("/System/Configuration/network", body=network, expect_json=False)


def disable_remote_providers(jf: Jellyfin) -> int:
    """Switch the internet providers off server-wide, as well as per library.

    Per-library `TypeOptions` is not sufficient on its own, and the gap is not
    theoretical — a first run leaks MusicBrainz lookups for every artist.

    `ProviderManager.CanRefreshMetadata` consults the library's options, but
    only when there *are* any:

        // Artists without a folder structure that are derived from metadata
        // have no real path in the library, so GetLibraryOptions returns null.
        if (item is MusicArtist && libraryTypeOptions is null)
            return true;

    A MusicArtist comes from tags rather than a folder, so it has no library
    path, so its options are null, so every provider is allowed through. The
    per-library switch cannot reach it.

    What does reach it is the other branch of `IsMetadataFetcherEnabled`:

        var itemConfig = GetMetadataOptionsForType(baseItem.GetType().Name);
        return itemConfig is null
            || !itemConfig.DisabledMetadataFetchers.Contains(name);

    So the server-wide `MetadataOptions` need every remote provider listed as
    disabled, for every type. Both layers are required: this one catches the
    items with no library options, the per-library one catches the rest.
    """
    server_config = jf.get("/System/Configuration") or {}
    options = {entry["ItemType"]: entry
               for entry in server_config.get("MetadataOptions") or []}

    for item_type in SERVER_METADATA_TYPES:
        entry = options.setdefault(item_type, {"ItemType": item_type})
        entry["DisabledMetadataFetchers"] = list(REMOTE_PROVIDERS)
        entry["DisabledImageFetchers"] = list(REMOTE_PROVIDERS)
        entry.setdefault("MetadataFetcherOrder", [])
        entry.setdefault("ImageFetcherOrder", [])
        entry.setdefault("DisabledSubtitleFetchers", [])
        entry.setdefault("SubtitleFetcherOrder", [])

    server_config["MetadataOptions"] = list(options.values())
    # Plugin repositories are the other thing that phones home on a timer.
    server_config["PluginRepositories"] = []
    jf.post("/System/Configuration", body=server_config, expect_json=False)
    return len(options)


def optimize_database(jf: Jellyfin, *, timeout: int = 600, say=_say) -> bool:
    """Run the server's own VACUUM/ANALYZE, once the library is populated.

    Jellyfin ANALYZEs right after migrations, which on a fresh server is
    before anything has been scanned, so the statistics SQLite keeps say
    BaseItems holds one row. Nothing corrects them until the six-hourly task
    fires. Until it does, the planner costs a full scan of BaseItems at
    nothing and plans the folder played/total count in the server's
    `ItemCountService.GetPlayedAndTotalCountBatch` as two nested ones: any
    query returning a Series, Season or BoxSet with user data attached then
    takes ~4s flat, whatever the page size. Leaf-only queries are unaffected,
    which is what makes it look like a client bug.

    Cheap (~0.1s on the standard tier) and it has to happen after the scan,
    so a server handed to a client is never left in that state.
    """
    if not jf.start_task(OPTIMIZE_TASK):
        say("  ! no database optimization task; statistics left as they are")
        return False
    done = jf.wait_for_task(OPTIMIZE_TASK, timeout=timeout,
                            interval=1.0, settle=1.0)
    say("  planner statistics rebuilt" if done
        else "  ! optimization did not finish in time")
    return done


def libraries_from_manifest(root: str) -> dict:
    """{folder: collection type} for what was actually built.

    Read from the manifest rather than assumed, so a partial build is
    provisioned as it is rather than as it was meant to be.
    """
    path = os.path.join(root, config.MANIFEST)
    try:
        with open(path, encoding="utf-8") as fh:
            libs = json.load(fh).get("libraries") or {}
    except (OSError, ValueError):
        libs = {}
    if not libs:
        libs = dict(config.LIBRARIES)
    return {name: kind for name, kind in libs.items()
            if os.path.isdir(os.path.join(root, name))}


def _for_library(setting: bool | frozenset, name: str) -> bool:
    """True, False, or the set of library names it is on for."""
    return name in setting if isinstance(setting, frozenset) else setting


def check_library_names(wanted: dict, **settings) -> None:
    """Refuse a library name that is not built, before touching the server.

    A misspelt name would otherwise turn the option off everywhere, and the
    only symptom is a scan that quietly produced nothing.
    """
    for option, setting in settings.items():
        if isinstance(setting, frozenset):
            unknown = sorted(setting - set(wanted))
            if unknown:
                raise ValueError(
                    f"{option}: no library named {', '.join(unknown)}; "
                    f"built: {', '.join(sorted(wanted))}")


def provision(jf: Jellyfin, root: str, *, admin_password: str,
              server_name: str = "stdjflib QA",
              chapter_images: bool | frozenset = False,
              trickplay: bool | frozenset = False,
              replace: bool = False, scan: bool = True,
              media_root: str | None = None, still_alive=None,
              live_tv_url: str | None = None, tuner_type: str = "m3u",
              tuner_count: int = 0, published_address: str | None = None,
              say=_say) -> dict:
    """Set up a server from whatever state it is in. Safe to re-run."""
    say("Waiting for the server")
    info = jf.wait_until_up(still_alive=still_alive)
    say(f"  {info.get('ServerName')} {info.get('Version')}")

    admin = ACCOUNTS[0]["name"]
    if jf.needs_setup():
        say("Running the first-time setup wizard")
        jf.run_startup_wizard(server_name=server_name, username=admin,
                              password=admin_password)
        say(f"  administrator: {admin}")
    else:
        say("Server is already set up")

    sign_in_admin(jf, admin, admin_password, say=say)

    count = disable_remote_providers(jf)
    say(f"Internet metadata off for {count} item types, server-wide")

    set_published_address(jf, published_address)
    if published_address:
        say(f"Published address: {published_address}")

    # The server may see the library at a different path than we do — a
    # container mount, most obviously — so what goes into the API is not
    # necessarily where this script read the manifest from.
    server_root = media_root or root
    wanted = libraries_from_manifest(root)
    check_library_names(wanted, chapter_images=chapter_images,
                         trickplay=trickplay)
    existing = {f["Name"] for f in jf.virtual_folders()}

    say(f"Libraries ({len(wanted)})")
    for name, kind in wanted.items():
        if name in existing:
            if not replace:
                say(f"  = {name} (already present)")
                continue
            jf.remove_library(name)
        jf.add_library(name, kind, [os.path.join(server_root, name)],
                       library_options(
                           chapter_images=_for_library(chapter_images, name),
                           trickplay=_for_library(trickplay, name),
                           auto_collection=name == config.AUTO_COLLECTION_LIBRARY))
        say(f"  + {name} ({kind})")

    say(f"Accounts ({len(ACCOUNTS)})")
    folder_ids = {f["Name"]: f["ItemId"] for f in jf.virtual_folders()}
    have = {u["Name"]: u for u in jf.users()}
    created = []
    for account in ACCOUNTS:
        name = account["name"]
        password = account["password"]
        if password == GENERATED:
            password = admin_password
        user = have.get(name)
        if user is None:
            try:
                user = jf.create_user(name, password)
            except ApiError as exc:
                say(f"  ! {name}: {exc}")
                continue
        policy = jf.default_policy()
        policy.update(account["policy"])
        if "folders" in account:
            policy["EnabledFolders"] = [folder_ids[f]
                                        for f in account["folders"]
                                        if f in folder_ids]
        jf.set_policy(user["Id"], policy)
        if account.get("configuration"):
            _apply_configuration(jf, user["Id"], account["configuration"])
        pw = account["password"] or "(no password)"
        say(f"  {name:16} {pw:12} {account['why'].splitlines()[0]}")
        created.append({"name": name, "password": password,
                        "id": user["Id"], "why": account["why"]})

    # We just rewrote the policy of the account we are signed in as. Nothing in
    # UpdatePolicyAsync revokes a session, and ACCOUNTS[0]'s policy only ever
    # grants — but everything after this point (Live TV, the scan) needs the
    # token, and a cheap authenticated call is a better way to find out than
    # the next real request failing somewhere unrelated.
    try:
        jf.get("/System/Info")
    except ApiError:
        say("  (admin session did not survive its own policy; signing in again)")
        jf.login(admin, admin_password)

    result = {"server": jf.base, "admin": admin, "password": admin_password,
              "libraries": wanted, "accounts": created}

    if live_tv_url:
        say("Live TV")
        result["live_tv"] = livetv.configure(
            jf, live_tv_url, tuner_type=tuner_type, tuner_count=tuner_count,
            replace=True, say=say)
        say("  refreshing the guide")
        # Channels do not exist until this runs, so a client pointed at the
        # server before it finishes sees an empty Live TV section rather than
        # a loading one.
        done = livetv.refresh_guide(jf, say=say)
        if not done:
            say("  ! guide refresh did not finish in time")
        result["live_tv"].update(livetv.summarise(jf, say=say))

    if scan:
        say("Scanning the library")
        jf.refresh_library()
        done = jf.wait_for_scan(
            on_progress=lambda p: print(f"\r  {p:5.1f}%", end="", flush=True))
        print("\r" + " " * 20 + "\r", end="")
        say("  scan finished" if done else "  scan still running (timed out)")
        refresh_disk_collections(jf, say=say)
        # After the scan, because a collection is made of ids and the items
        # have to exist before they have any.
        if boxsets.API_COLLECTIONS:
            say("Collections the API makes (the ones that survive a restart)")
            result["api_collections"] = create_api_collections(
                jf, root, server_root, say=say)
        # After the scan for the same reason: the folder has to exist before
        # it has an id to write a description onto.
        result["folder_overviews"] = apply_folder_overviews(
            jf, server_root, say=say)
        # After the scan for the same reason, and after the folders because
        # the two are the same kind of write: a season that has no folder of
        # its own can only be described through the API.
        result["season_overviews"] = apply_season_overviews(jf, say=say)
        counts = jf.counts()
        result["counts"] = counts
        interesting = [(k, v) for k, v in sorted(counts.items()) if v]
        say("Item counts")
        for key, value in interesting:
            say(f"  {key:22} {value}")

    # Last, because it is the state of the database as handed over that the
    # statistics have to describe.
    say("Optimizing the database")
    result["optimized"] = optimize_database(jf, say=say)

    return result
