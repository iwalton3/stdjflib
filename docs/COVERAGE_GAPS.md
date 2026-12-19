# Library coverage gaps — work items

What a client has to get right that this library does not yet exercise. Same
shape as jellyfin-mpv-shim's `docs/PERMISSION_GAPS.md`, and for the same
reason: a gap is only actionable if the write-up says what is missing, what
client path it leaves untested, and how you would know it was fixed.

Append **— FIXED** to a heading and a "What shipped" paragraph when one
lands. Keep the section: the record of what was wrong is worth more than a
tidy file.

The principle: **a fixture that omits a case does not leave it untested, it
makes the failure unreachable while the suite reports a pass.** A client
whose book support is exercised only against three EPUBs and one CBZ will
look correct right up until someone points it at a real library.

---

# Books

Raised 2026-08-06 while researching Jellyfin's book support for the shim,
which is about to implement audiobooks and download-and-open. `build_books`
(`stdjflib/libraries.py:1534`) currently emits **three EPUBs** under
`<author>/` folders and **one four-page CBZ** under `Comics/` (both since
superseded; comics now hold fifteen pages, and `Long Form/` holds a
twenty-four chapter EPUB and a 240-page PDF). That is the
whole Books library.

Two things already in place that these items build on, so none of this is
new machinery:

* `config.py:47` maps `Books` → collection type **`books`**, which is what
  makes Jellyfin's `BookResolver` and the audiobook branch of
  `AudioResolver` fire at all. Nothing below works without it, and it is
  already correct.
* **Chapters are solved.** `Recipe.chapters` (`recipes.py:73`),
  `generate.py:_chapter_metadata` writing FFMETADATA, and `verify.py`
  re-probing chapter counts all exist and are used by the `x-chapters`
  recipe. The audiobook item below needs them pointed at an audio-only
  recipe, not built.

## 1. There are no audiobooks anywhere in the Books library — FIXED

The largest gap by far, and the one most likely to be built against first.

Jellyfin models an audiobook as `AudioBook : Audio` — an ordinary audio item
with real `MediaSources` and real duration — and it only resolves that way
**inside a `books` collection** (`AudioResolver.cs:64`). The Music library
cannot stand in for it: the same file there resolves as `Audio` and takes a
different path through every client.

**Two shapes are needed, because the server produces two and clients must
handle both:**

| Shape | What the server returns |
| --- | --- |
| A single `.m4b` with embedded chapters | **one** item, with real Chapter rows |
| A multi-file rip (`Chapter 01.mp3`, …) | **N** separate items joined only by `SeriesName`/`SeriesId` |

For the second, `AudioBookListResolver` stacks the files at scan time for
*naming*, but the API still hands back N items. So "chapter 7" means a
chapter marker in one case and item 7 in the other — two code paths for one
user gesture, and only the first reuses a client's existing chapter UI. A
fixture with only one shape leaves the other silently untested.

Chapter extraction is enabled specifically for this type
(`AudioFileProber.cs:107`, `ExtractChapters = item is AudioBook`), so the
single-file case is also the only way to exercise that server path at all.

**Shape of the work.** An audio-only recipe (`video=None`) with `chapters`
set, in an MP4-family container, plus a `build_books` section that writes
one of each shape. Formats the resolver accepts include `.m4b`, `.m4a`,
`.mp3`, `.opus`, `.flac` (`995d56d5ff` upstream). `.m4b` is the one worth
having, since it is what carries chapters in the wild; note that ffmpeg
wants an MP4 muxer and the `.m4b` extension, which is a muxer/extension
mismatch worth checking rather than assuming.

**How you would know it worked.** `verify` re-probes the chapter count.
Against a server: the single file comes back as one item with populated
`Chapters`, the multi-file rip as several sharing a `SeriesName`.

**What shipped.** Seven recipes carrying `library="Books"` — declared in
`recipes.py` so `verify` re-probes them, placed by `build_books` because an
audiobook only resolves as one inside a `books` library — plus
`Recipe.container_tags`, written into the FFMETADATA file the chapters
already go through. `Elena Farrow/The Lantern Keeper/The Lantern Keeper.m4b`
is the single chaptered file, alone in a folder so the server's directory
branch fires; `Gus Gupta/The Divided Account/Chapter 01-06.mp3` is the rip.

Measured on 12.0: the `.m4b` comes back as **one** `AudioBook` with **8
chapter rows**, 240 s, named after the folder. The rip comes back as **six**
`AudioBook` items. Both shapes are as this section predicted.

**Two things here were wrong.**

*`SeriesName` does not join the rip — `Album` does.* `AudioBook` implements
`IHasSeries`, so the field is there, but **nothing in the server ever sets
it**: the only writers are `BookResolver` and the comic and OPF readers, all
of which produce `Book`. Measured: `SeriesName` is null on all seven items.
What actually groups them is the `album` tag, and `AudioFileProber` has a
dedicated audiobook branch that reads `album_artist` as the **Author** and
`composer` as the **Narrator** (Audiobookshelf's convention). The fixtures tag
all of it, and both people arrive with the right `PersonKind`. A client
grouping a multi-file audiobook must use `Album`/`AlbumArtist`; `SeriesName`
is a field that exists and is always empty.

*The mechanism behind "N items" is a fall-through, not stacking.*
`StackResolver.ResolveAudioBooks` groups **by directory**, so the six parts
become one stack of six, and `AudioResolver` drops any stack with more than
one file outright. Zero items is what saves them:
`LibraryManager.ResolvePaths` only takes a multi-item resolver's answer
`if (result?.Items.Count > 0)`, so it falls through and resolves each file on
its own. This is fragile in a way worth writing down — a *seventh* audio file
in that folder that does not stack with the rest would make the folder yield
one item, the early return would fire, and the six parts would vanish from the
library with nothing logged. `test_books.py` asserts that folder holds only
rip parts.

*And on the muxer:* `-f m4b` does fail, exactly as this section suspected —
"Error initializing the muxer for x.m4b: Invalid argument". Both `mp4` and
`ipod` work and write the same chapters. `MUXERS` maps `m4b` to **`ipod`**,
which is what ffmpeg picks from the extension itself and which stamps the
MPEG-4 audio brand rather than `isom`.

## 2. There is no PDF — FIXED

`BookResolver` accepts `.pdf`, the server counts its pages with PDFium and
stores `pageCount * 10000` as `RunTimeTicks`, and **no cover image is
extracted at all** — there is no PDF image provider, so a PDF is the one
book type that renders with blank artwork unless a sidecar supplies it.

That "no artwork" case is worth having *because* it is ugly: a client's
placeholder path for a book-shaped item with no poster is otherwise never
drawn.

**Shape of the work.** A minimal valid PDF of a few pages. This must not add
a dependency — a small PDF is writable by hand as bytes, the same line
`vobsub.py` already takes for a hand-written encoder. Page count is the
assertion (`RunTimeTicks / 10000`).

**What shipped.** `books.pdf_bytes` writes one by hand: numbered objects, a
cross-reference table of byte offsets, a trailer. Validated with `qpdf
--check` (no syntax or stream errors), `pdfinfo` and `mutool`, and
round-tripped in `test_books.py` through a reference reader that walks the
**xref** where `books.pdf_page_count` scans for page objects — the two agree
only if the offsets and the object graph are both right, and a real reader
falls back to scanning a file whose xref is broken, so a writer with wrong
offsets looks perfect everywhere else.

**Two** of them, at 6 and 3 pages, so the number is visibly read rather than
echoed. Measured on 12.0: `RunTimeTicks` 60000 and 30000, and **no
`ImageTags` at all** — the no-artwork case is real and is the only book in
the library without a cover, because turning the extractors back on (below)
gave every comic one.

**One thing this section did not say:** the page count is **new in 12.0**.
`ProbeProvider`'s `Book` overload arrived in commit `9e996d612c`, which
`git tag --contains` puts in `v12.0-rc3` and no 10.11 tag; `PDFtoImage`
(PDFium) is a hard NuGet dependency of `MediaBrowser.Providers`. On the
official 10.11 container image a PDF resolves with **no runtime at all**, and
so does a comic archive. The fixture is right either way; the assertion is
only available on 12.0.

## 3. Nothing exercises the resolves-but-unplayable formats — FIXED

`BookResolver` accepts `.azw`, `.azw3`, `.mobi` and `.cba`, so the server
catalogs them as ordinary Books with metadata and artwork — but no client
can open any of them. jellyfin-web's three players claim only epub, pdf and
the four comic archives; everything else browses and then dead-ends.

A client has to decide what to do at that point (offer download, say the
format is unsupported, hide the play button) and today has nothing to decide
it against.

**Shape of the work.** One file of a couple of these extensions. Content can
be trivial — the point is the resolve and the absent player, not the format.
Worth a note in the library README so it does not read as a broken file.

**What shipped.** `Unopenable Formats/A Kindle Format Book (2011).azw3` and
`A Mobipocket Book (2005).mobi`, each a genuine PalmDB header — which is what
both formats actually are — with a plain-text trailer saying what it is and
why it is empty. Two files, so the folder is not itself a one-book directory.
Measured: both resolve as `Book` with the year and `SeriesName` parsed, and
`RunTimeTicks` **null**, because neither extension is in the page-count
switch.

**`.cba` is not accepted and never was.** `BookResolver._validExtensions` is
exactly `.azw .azw3 .cb7 .cbr .cbt .cbz .epub .mobi .pdf`. A `.cba` resolves
to nothing at all and would have sat in the library as a file with no item —
the worst possible fixture, since it looks like coverage and is invisible.
The list is restated in `test_books.py` and every fixture is checked against
it.

**`.cbt` earned its place instead of a fake `.cbr`.** A RAR cannot be written
from the standard library, and a zip renamed `.cbr` would be a lie about the
format. A `.cbt` is a tar, `tarfile` writes one, and SharpCompress reads it —
so `Ignored Internal Info 005.cbt` is a real archive of its claimed format
that answers the same question, and it does double duty in item 4.

## 4. The three comic metadata dialects are untested — FIXED

Jellyfin reads comic metadata three different ways and the single CBZ
exercises none of them:

| Provider | Where it reads from | Restriction |
| --- | --- | --- |
| `ExternalComicInfoProvider` | `ComicInfo.xml` **beside** the archive | any archive type |
| `InternalComicInfoProvider` | `ComicInfo.xml` **inside** the archive | **`.cbz` only** |
| `ComicBookInfoProvider` | ComicBookInfo JSON in the **zip comment** | **`.cbz` only** |

The two `.cbz`-only restrictions are the interesting part: the same metadata
in a `.cbr` is ignored, which is a real behaviour a client may have to
explain.

Also untested: **cover selection**. `ComicImageProvider` looks for an entry
literally named `cover.<ext>` and otherwise takes the first image by sorted
key. A comic whose pages sort such that page one is *not* first, or one that
names a cover explicitly, are different paths — and the current fixture's
`001.jpg`-style naming exercises only the lucky case.

**Shape of the work.** A CBZ per dialect, plus one with an explicit
`cover.jpg` and one whose sort order would pick the wrong page without it.
Only `.cbz` needs writing by hand; `zipfile` already does it, and note the
existing builder writes **stored** (`ZipFile(path, "w")` defaults to
`ZIP_STORED`), which is realistic and worth keeping.

**What shipped.** Seven archives in `Books/Comics/`, driven by a `COMICS`
table so the isolation property is testable without building anything. Each
carries **exactly one** dialect, which matters more than this section said:
`ComicProvider` asks its providers in a fixed order — ComicBookInfo, external,
internal — and takes the **first** that finds anything, so an archive carrying
two would only ever demonstrate which one is first. Every dialect sets a
`Title` naming itself, so a comic showing its filename is a comic whose
metadata was not read and you can see that without opening anything.

Measured on 12.0: "Sidecar ComicInfo Dialect", "Internal ComicInfo Dialect"
and "ComicBookInfo Dialect" all came back with their series, index and year.
`Ignored Internal Info 005.cbt` came back named after its **filename** with
`SeriesName` "Comics" — the `.cbz`-only restriction, demonstrated with the
same bytes in an archive the server otherwise reads perfectly well (it still
extracted a cover and counted the entries).

Cover selection: the served `Primary` image was downloaded for all seven and
**byte-matched against the archive entries**. Every one matched the entry
`books.archive_cover` predicts — `cover.jpg` for `Named Cover 007.cbz`, and
`000 - Scan Credits.jpg` for `Scan Credits Cover 006.cbz`, which is the
realistic way the sort rule goes wrong (a scanlator credit page filed ahead of
page one). The two are otherwise identical archives, so the difference between
their covers is the rule and not the artwork.

**A page count is an entry count.** `ProbeProvider` counts every non-directory
entry, so an internal `ComicInfo.xml` makes a fifteen-page comic report
sixteen.
Measured (40000 vs 50000 ticks). Stated rather than corrected: a client
showing five is reading the server correctly.

**And the reason none of this was visible at first:** `provision.py` set
`"ImageFetchers": []` for every type. `ProviderManager.CanRefreshImages`
returns early for an `ILocalImageProvider` and *nothing else*, so an
`IDynamicImageProvider` — one that derives a picture from the file itself,
with no network anywhere — was gated by the same array that keeps TMDB out.
Every book in the library came back with no artwork, and the whole of this
item was unreachable. `LOCAL_IMAGE_EXTRACTORS` now names the two local book
extractors for `Book` only; `test_server.py` forbids a remote provider ever
appearing in that list.

## 5. No book uses the filename conventions the resolver parses — FIXED

`Emby.Naming/Book/BookFileNameParser` pulls **name, index number, parent
index, year and series name** out of the filename, and `SeriesName` falls
back to the parent directory. `Book` implements `IHasSeries`, so a client can
group books into series — but there is no real `Series` entity behind it,
only denormalized `SeriesName`/`SeriesId` fields, which is exactly the kind
of half-relationship that gets a client's grouping wrong.

The current three EPUBs are `<Author>/<Title>.epub`, which parses to a name
and nothing else. Untested: numbered volumes, a year in the filename, a
series folder, and the **single-file-in-a-directory** case (`BookResolver`
treats a directory holding exactly one supported file as one book, and
*only* if it holds exactly one).

**Shape of the work.** A series folder of numbered volumes, at least one
with a year, and one book alone in its own directory. Filenames are the
whole test, so keep them ordinary rather than clever.

**What shipped.** `Ines Imani/` holds six books — and the *number* is the
point, which this section missed. `BookResolver` treats a folder holding
**exactly one** supported file as one book named after the **folder**, and
only stops doing so at the second. So before this change the entire library
was one-book folders and `BookFileNameParser` **never ran at all**: measured
on the pre-existing library, all three EPUBs and the lone CBZ resolved as
directory-books, and `Books/Comics/A Test Comic 001.cbz` came back as an item
called "Comics".

The shelf covers regex 2 (`Ascent (The Meridian Cycle, #1) (2018)` — name,
series, index and year), regex 1 (`The Meridian Cycle #3 (2020)`), regex 3
(`01 - The Early Years (2015)`, whose `SeriesName` falls back to the parent
folder), the `v02 c015` comic convention (`ParentIndexNumber` 2,
`IndexNumber` 15, suffix not stripped) and regex 4. `Jo Jansen/The Solitary
Volume (2001)/` is the directory case, and it comes back with `SeriesName`
**empty** where the same filename loose would inherit the folder — the two
paths disagree, which is the half of this that is easiest to get wrong.

The parser is **ported into `test_books.py` and pinned against Jellyfin's own
vectors** from `BookResolverTests.cs`, so a drifted port fails there rather
than in a library nobody re-reads.

**Two corrections.**

*There is no "empty name" case.* Regex 1 has no `name` group, so
`BookResolver` sets `Name` to the empty string — and
`ResolverHelper.EnsureName` then backfills it from the filename. Measured: the
item is called "The Meridian Cycle #3 (2020)", not nothing. What a client is
actually handed is an item whose *title is a filename*, `#` and bracketed year
and all, in a correctly parsed series. Still worth having; not what it sounds
like.

*An EPUB's `dc:title` beats the filename parse, and nearly destroyed this
item.* `EpubProvider` reads the OPF and overwrites `Name`. Every shelf EPUB
originally embedded its own filename as its title, so the first live scan
reported "Ascent (The Meridian Cycle, #1) (2018)" and told you nothing about
the parser. Each EPUB now embeds *the name the parser should produce*, the row
the parser gives no name to is a PDF because no provider reads one, and
`test_books.py` holds the two to each other. The three author folders are the
deliberate version of the same behaviour and are left as they were.

---

---

# Books — what is still missing

Raised 2026-08-06 while closing the five above.

## 6. Books ship no NFO, and cannot

There is no `BookNfoParser` and no `BookNfoSaver` in
`MediaBrowser.XbmcMetadata`, and `BaseNfoProvider<T>` is subclassed for Movie,
Video, MusicVideo, Series, Season, Episode, MusicAlbum and MusicArtist and
nothing else. So the project-wide invariant that **every item ships an NFO
with `<lockdata>true`** has an exception it cannot avoid: an NFO beside a
`.epub` is read by nobody, and writing one would be a file that looks like
coverage and is inert.

Two consequences worth someone's attention rather than a fixture:

* `IsLocked` is never true for a Book, so the usual "an NFO change never
  reaches an item the server already scanned" does not hold here — a book's
  local providers re-run on an ordinary scan. What keeps the library off the
  internet is the two provider layers, both of which already list `Book` and
  `AudioBook`.
* Every field this library sets through an NFO elsewhere — tagline, critic
  rating, custom rating, countries, cast — is simply **absent** on every book.
  A client's book detail page is therefore tested against nearly empty
  metadata. The only ways in are `ComicInfo.xml`, ComicBookInfo and the OPF,
  and only the comics use them.

## 7. Two more local metadata dialects are untested

* **`OpfProvider`** reads a loose `.opf` beside *any* book —
  `<name>.opf`, then `content.opf`, then `metadata.opf`, which is Calibre's
  spelling and therefore extremely common in real libraries. Nothing here has
  one, so the whole Calibre-shaped case is untested, including
  `calibre:series`/`calibre:series_index` (the only route by which a
  non-comic book gets a `SeriesName` from metadata rather than from its path)
  and `calibre:rating`.
* **`EpubImageProvider`** finds a cover through four different OPF spellings
  in order. Every EPUB here has none, so no book in the library exercises it
  and the EPUBs are the only items left with no artwork besides the PDFs.

## 8. `.cbr` and `.cb7` resolve and nothing here is one

Both are on `BookResolver`'s list and both are read by SharpCompress for
covers and page counts. Neither can be written from the standard library, so
`.cbt` stands in for the archive-type question. That is honest for the
metadata restriction — which is about the extension — but it leaves RAR and
7z decoding themselves untested, and `.cbr` is by far the most common comic
archive in the wild. Closing it means either a checked-in fixture or a
hand-written RAR store-mode writer; the first breaks "everything is generated
or licence-checked", the second is a real piece of work for one file.

## 9. No audiobook was long enough to hold a resume position — FIXED

Raised 2026-08-06 by the shim's audiobook work, and the reason it is worth a
section rather than a line: **the fixtures made the failure unreachable while
reporting a pass.** Every audiobook here resolved, played, reported progress
and came back with `PlaybackPositionTicks` 0, and nothing anywhere said why.

`UserDataManager.UpdatePlayState` has an arm of its own for `AudioBook`, and
its thresholds are **minutes**, not percentages — unlike the video arm
directly above it, which uses `MinResumePct` (5), `MaxResumePct` (90) and
`MinResumeDurationSeconds` (300):

```csharp
else if (positionTicks > 0 && hasRuntime && item is AudioBook)
{
    var playbackPositionInMinutes = TimeSpan.FromTicks(positionTicks).TotalMinutes;
    var remainingTimeInMinutes = TimeSpan.FromTicks(runtimeTicks - positionTicks).TotalMinutes;
    if (playbackPositionInMinutes < _config.Configuration.MinAudiobookResume)   // default 5
        positionTicks = 0;                       // ignore progress near the start
    else if (remainingTimeInMinutes < _config.Configuration.MaxAudiobookResume // default 5
             || positionTicks >= runtimeTicks)
    { positionTicks = 0; data.Played = playedToCompletion = true; }             // finished near the end
}
```

Nothing else in that arm consults the runtime, so what an item can express is
decided by its length alone:

| Runtime | What any reported position can do |
| --- | --- |
| under 5 min | nothing. Always zeroed, and `Played` is never set — the first test wins and returns before it is reached |
| 5 to 10 min | can be marked **played**; can never hold a position |
| 10 min and over | resumable anywhere in `[5 min, runtime − 5 min]`; played under 5 min from the end |

The fixtures were a 240 s `.m4b` and 20 s rip parts — both under both
thresholds, so **no resume or played-by-playback behaviour for an audiobook
was reachable at all**. Measured against 12.0 before this landed: positions of
30 s, 120 s, 200 s and 235 s into `The Lantern Keeper` each stored 0 and left
`Played` false.

**What shipped.** Two more fixtures, not two longer ones. The short pair is
the "too short to resume" case, which is real coverage and is what makes
playing one to its end cheap, so lengthening it would have deleted a case
rather than added one — one fixture, one property.

| Fixture | Shape | Runtime | Chapters |
| --- | --- | --- | --- |
| `Hana Halloran/The Overnight Vigil/The Overnight Vigil.m4b` | single file | 24 min | 6, of 4 min |
| `Kai Kowalski/The Slow Crossing/The Slow Crossing Part 01-03.mp3` | rip, 3 parts | 12 min each | none |

`The Overnight Vigil` reaches all three answers on one item — 6:00 and 12:00
resume, 21:00 zeroes the position and marks it played, 2:00 is discarded as
just-started — and its chapter markers are placed so that a chapter *jump*
lands on either side of both thresholds as well. `The Slow Crossing`'s parts
are long enough for a part to be finished by playback (8:00 does it, 6:00
resumes instead), which is what makes folder-level resume — "the first part
not yet finished" — testable at all.

**Measured on 12.0 once they were scanned**, by reporting progress through
`POST /Sessions/Playing/Progress` and reading `UserData` back. Both
comparisons are strict, so a position exactly on a threshold is *kept*:

| Item | reported | stored | `Played` |
| --- | --- | --- | --- |
| `The Overnight Vigil` (1440 s) | 2:00 | 0 | false |
| | 4:59 | 0 | false |
| | **5:00** | **5:00** | false |
| | 6:00 / 12:00 | as reported | false |
| | 18:59 (5.02 min left) | as reported | false |
| | **19:00** (exactly 5 min left) | **19:00** | false |
| | 21:00 | 0 | **true** |
| | 24:00 (the end) | 0 | **true** |
| `The Slow Crossing Part 01` (720 s) | 2:00 | 0 | false |
| | 6:00 / 7:00 (exactly 5 min left) | as reported | false |
| | 7:01 | 0 | **true** |
| | 8:00 | 0 | **true** |
| `The Lantern Keeper` (240 s) | 0:30, 2:00, 3:20, 3:55 | 0 | false |
| `Chapter 01` of the rip (20 s) | 0:05, 0:10, 0:19 | 0 | false |

Two more results from the same run, both of which a client will otherwise
meet as surprises:

* **"Cannot be marked played" means by *playback* only.** `POST
  /UserPlayedItems` sets `Played` on the 240 s `.m4b` perfectly well — it is
  `UpdatePlayState` that never gets there. A client offering a manual "mark as
  played" is fine on a short audiobook; one that expects playing it to the end
  to do the same thing is not.
* **A `Book`'s position really is stored verbatim.** Reporting 1000, 10000 and
  100000 ticks against `The Long Novel` stored exactly those, with `Played`
  false — no threshold, no rounding, on an item whose whole `RunTimeTicks` is
  10000000. So the two book-ish types behave in opposite ways: an audiobook
  discards small positions and a book keeps them exactly.

Both are mono at 32k: the content is a sine tone and the length is the
fixture, so the short pair's 64k stereo would be four times the bytes for
nothing under test. Together they are ~14.5 MB.

Three things around the arm that a client has to know and no fixture can say
on its own:

* **`Audio` does not override `SupportsPositionTicksResume`, and `AudioBook`
  does.** So the same file in `Music/` cannot hold a resume position under any
  circumstances — `UpdatePlayState` computes one and the last lines of the
  method throw it away. Resume is a property of resolving inside a `books`
  library, not of the file. Read from source, **not** measured: every track in
  `Music/` is under `MinResumeDurationSeconds`, so the video arm zeroes it
  first and no fixture here can tell the two reasons apart.
* **A `Book` is excluded from *both* arms** (`item is not AudioBook && item is
  not Book` on the first, `is AudioBook` on the second), and it supports
  played status and position resume. So an EPUB's or a PDF's reported position
  is stored **verbatim, with no threshold of any kind** — the opposite of the
  audiobook rule, on items whose `RunTimeTicks` is a page count times 10000.
  Measured, not only read: see the table above.
* The two numbers are server configuration, not constants:
  `ServerConfiguration.MinAudiobookResume` and `MaxAudiobookResume`. A server
  configured differently moves every boundary above, so a client must not hard
  code five minutes — and the fixtures here are built against the defaults,
  which is what `provision` leaves in place.

## 10. Every books folder held exactly one book — FIXED

Raised 2026-08-06 by the shim's audiobook QA. A books folder is asked one
question a client cannot avoid answering — **one book, or several?** — and
every folder here answered it the same way, so the rule could not be wrong.

The two answers are not variations on one another. Chapters of one book are a
**chapter list**: rows that seek within a single work. Several books are a
**gallery**: tiles that open different works. Draw the second as the first and
every book after the top one is hidden behind a row that plays it.

**`Album` is the only field that can tell them apart.** Nothing in the server
sets `SeriesName` on an `AudioBook` (§1), there is no album *entity* to point
at, and the parts are N unrelated items that survive the scanner one at a
time. So one distinct album is one book and several albums are several books —
and a fixture where every folder holds one album leaves that whole branch
unreachable while the suite reports a pass.

**What shipped.** Two more author folders, and neither is a longer version of
anything already here.

| Fixture | Shape | What comes back |
| --- | --- | --- |
| `Lior Levy/The Copper Bell.m4b`, `The Winter Ferry.m4b`, `The Paper Bridge.m4b` | three single-file books loose in the author's folder | **three** AudioBooks, three distinct albums, no subfolder |
| `Mo Mensah/The Glass Orchard.m4b`, `The Quiet Ledger.m4b` + `Mo Mensah/The Falling Tide/Part 01-02.mp3` | a rip in a subfolder *and* loose books beside it | **two** AudioBooks and a `Folder`, in one directory |

`Lior Levy/` is what a real library looks like when audiobooks are filed by
author rather than by book, and it is the several-albums case. `Mo Mensah/` is
the case where a folder's children are **not all audiobooks** — no row in a
track list can open a folder, so it cannot be a chapter list at any level, and
nothing else here is that shape.

Two minutes each, and deliberately so: they exist to be *listed*, not resumed,
and both resume lengths are already fixtures (§9). Two minutes is under
`MinAudiobookResume`, so no position they report can be stored at all — which
is the right answer for fixtures whose whole subject is the shape of a folder.
The single-file ones also carry **no chapter markers**, which is a case of its
own: every single-file audiobook here until now had them, so "a book with
nothing to expand" had no fixture.

### The resolver findings, which are worth more than the fixtures

All measured against 12.0, by scanning a throwaway books library of probe
files and reading the items back.

**Several differently-named single files in one folder really do come back as
separate items.** This was the open question — the note in `recipes.py` said a
non-stacking file in a rip's folder "would produce one item and hide the
other six", and three loose books is exactly that shape. It does not happen,
and the reason is worth stating exactly:
`StackResolver.ResolveAudioBooks` groups **by directory and by nothing else**,
so *every* audio file in a folder lands in one stack regardless of its name.
`ResolveMultipleAudio` then drops that stack for holding more than one file
(`if (resolvedItem.Files.Count > 1) continue;`), the folder yields **zero**
items, `ResolvePaths` only takes a multi-item resolver's answer
`if (result?.Items.Count > 0)`, and every file falls through and resolves on
its own. Three books in, three AudioBooks out, named from their tags.

**The dangerous count is one, not seven.** The hiding case is real, and it is
the *opposite* of what was predicted: a folder yields exactly one item when it
holds exactly **one** audio file, and then `AudioResolver.FindAudioBook` turns
the whole directory into that one audiobook. Measured: an author folder
holding one loose `.m4b` and a subfolder with a two-part rip came back as
**one** AudioBook, parented to the library root, with the rip's two parts
**absent from the library entirely** and nothing logged. That is why
`Mo Mensah/` holds two loose books rather than one, and
`test_books.py:test_a_mixed_folder_never_holds_exactly_one_loose_file` is what
keeps it that way.

**A one-book folder is not flattened — the folder *is* the item.** This
answers the observation that `The Overnight Vigil` and `The Lantern Keeper`
come back parented to their *author* folder rather than to the per-book folder
their paths suggest. Nothing is being flattened: `AudioResolver.Resolve` runs
on the **directory**, `FindAudioBook` finds exactly one audiobook inside it,
and the directory resolves *as* that audiobook —

```csharp
item.IsInMixedFolder = false;
item.Name = Path.GetFileName(item.ContainingFolderPath);   // the folder's name
```

— taking the file's `Path`, the folder's `Name`, and the folder's parent as
its own parent. So the per-book directory never exists as an item at all, and
a client's folder-based grouping must not expect one. The same is true of a
one-book folder holding an EPUB (`BookResolver`'s directory branch), which is
why `Ada Alvarez/` and `Jo Jansen/` hold Books directly.

A consequence a client feels: **there is no `Folder` to hang anything on for a
single-file book.** Artwork, a description, user data — anything a folder
could carry belongs to the item itself. Only a *rip* leaves a real `Folder`
behind.

**The item's name is the `title` tag, not the filename and not the folder.**
`AudioFileProber` ends with `audio.Name = trackTitle` guarded by nothing but
`LockedFields` — `EnableEmbeddedTitles` is **not** consulted, unlike video.
Measured: a file called `Eta File One.mp3` tagged `title=Eta Tag Title One`
came back named `Eta Tag Title One`. So "named after the folder" holds here
only because every fixture's `title` tag agrees with its folder, which
`test_books.py` now pins. It is the audio counterpart of `dc:title` beating
the filename for an EPUB.

## 11. Nothing in the Books library had a description — FIXED

Raised 2026-08-06 alongside §10. `Overview` was empty on every audiobook, on
every book in an author folder, and on every folder — so a client's
description rendering had nothing to draw and could not be wrong. (Two comics
and the two EPUB 2 fixtures did have one, from ComicInfo and from OPF 2
metadata, which is how the gap survived a casual look.)

**Where a description comes from is different for each of the three, and one
of them has no answer at all.**

### An audiobook: the file's tags, in a tag that depends on the container

`AudioFileProber` gives `AudioBook` an arm of its own — it is the only audio
type with one:

```csharp
var trackDescription = GetSanitizedStringTag(track.Description, audio.Path);
var trackComment     = GetSanitizedStringTag(track.Comment, audio.Path);
var overview = !string.IsNullOrWhiteSpace(trackDescription)
                 ? trackDescription : trackComment;
```

`track` is an ATL `Track`, and **which ffmpeg tag reaches which of those two
fields is not the same in every container.** Measured against ATL 7.15.3 (the
version the server builds with) by reading the files directly, and confirmed
end to end against 12.0:

| container | ffmpeg `-metadata` | what is written | ATL field | reaches Overview |
| --- | --- | --- | --- | --- |
| m4b / mp4 | `description` | the `desc` atom | Description | yes |
| m4b / mp4 | `comment` | the `©cmt` atom | Comment | yes, as the fallback |
| mp3 | `TIT3` | an ID3v2 `TIT3` frame | Description | yes |
| mp3 | `description` | `TXXX:description` | *none* | **no** |
| mp3 | `comment` | `TXXX:comment` | *none* | **no** |
| mp3 | a real `COMM` frame | `COMM` | Comment | yes — but ffmpeg cannot write one |

**The MP3 rows are the finding.** The obvious spelling is silently inert: a
`.mp3` tagged `-metadata comment=...` probes fine, resolves fine, plays fine
and comes back with no description, with nothing logged anywhere. ffmpeg has
no route to a `COMM` frame at all — `-metadata comment=` and even
`-metadata COMM=` both end in a `TXXX` user frame, which ATL files under
`AdditionalFields` and the server never looks at. A *properly structured*
`COMM` written by hand **is** read (measured), so a rip tagged by anything but
ffmpeg reaches Overview by the other branch; from ffmpeg, `TIT3` is the one
well-formed frame that lands on either field.

`recipes.py` carries that table beside the tags it writes, and
`_audiobook_tags` refuses a `comment=` for a container the server never reads
one from — a tag nothing reads is a fixture that looks like coverage.

### A book: `dc:description` in the OPF, and nothing else

`OpfReader` reads `//dc:description` into `Overview` and never checks the
package version, so it is one of the handful of OPF fields an **EPUB 3** can
express — most of that reader is `calibre:*` and `opf:scheme` spellings only
an EPUB 2 has (see §7's neighbours). It is also the only route there is: with
no Book NFO parser (§6), an `.nfo` beside a book is read by nobody, and a PDF
has no metadata the server reads at all.

### A folder: **nothing on disk can give one a description**

`BaseNfoProvider<T>` is subclassed for Movie, Video, MusicVideo, Series,
Season, Episode, MusicAlbum and MusicArtist. `MediaBrowser.LocalMetadata`
provides for `BoxSet` and `Playlist`. **There is no local metadata provider
for `Folder` of any kind** — no NFO parser, no XML provider, nothing. Measured
rather than assumed: a `folder.nfo` and an `album.nfo` written beside a rip's
parts, both carrying a `<plot>`, left the folder's Overview null after a
scan. None is shipped, for the same reason no other NFO is shipped in Books:
a file that looks like coverage and is inert is worse than an absence.

The API is the only route, and it works: `POST /Items/{id}` with the folder's
DTO and an `Overview` set sticks and is served back — which is what the
metadata editor in the web client does. `provision.apply_folder_overviews`
does exactly that after the scan, and verifies it by reading the value back.

This is the one fixture in the library that lives in the **database** rather
than in the files, and it earns the exception: a client's rule is that a
folder-level description **wins** over the per-file one, and without a folder
that has one, "the folder's, else the first part's" and "always the first
part's" are the same program.

**What shipped**, and the strings are all different from each other on
purpose, so which one a client surfaced is visible on screen rather than
inferred:

| Fixture | Where the description lives | What it proves |
| --- | --- | --- |
| `The Overnight Vigil` | `description` **and** a different `comment` | Description wins; the comment says so if you ever see it |
| `The Lantern Keeper` | `comment` only, no `description` at all | the fallback branch, which nothing else reaches |
| `The Slow Crossing` Parts 01-03 | one `TIT3` frame each, all different | which part a folder's description is read off |
| `Kai Kowalski/The Slow Crossing/` (the folder) | the API, after the scan | a folder-level description **beating** the parts' |
| `The Divided Account` (6 parts) | nowhere, deliberately | "this book has no blurb at all" |
| `Lior Levy`'s three books | `description` each, all different | a gallery of three showing three blurbs, not one |
| `Mo Mensah`'s two books and rip | `description` / `TIT3` | the mixed folder, described at both levels |
| `The Standard Reference` (EPUB 3) | `dc:description` in the OPF | the only route to a `Book`'s description |

## The calibre:series conflict — SETTLED, and its successor closed

A Book gets a `SeriesName` from its path via `BookFileNameParser` and another
from `calibre:series` via the OPF. **The OPF wins, and so does its
`series_index`.** Measured on 12.0 against
`The Contested Field (Filename Series, #4) (2011).epub`, whose filename parses
`Filename Series` / 4 and whose OPF names `Opf Series` / 9: the item comes
back `Opf Series` / 9, and stays there across a second `FullRefresh`.

**The earlier prediction here was wrong.** This document previously reasoned
from `BookMetadataService.MergeData`'s guard —
`replaceData || string.IsNullOrEmpty(target.Item.SeriesName)` — that a
filename-parsed series would block the OPF. The guard is real and
`BookResolver` really does set `SeriesName` at resolve time, but
`MetadataService.RefreshMetadata` never merges into the resolved item: it
merges into `new MetadataResult<T> { Item = CreateNew() }`, copying across
only `Path`, `Id`, `ParentIndexNumber` and the two metadata-language fields.
The target is therefore empty of both fields no matter what the filename said,
and the OPF always lands.

**The `ParentIndexNumber` successor question — CLOSED, and unreachable.**
This section previously proposed one more fixture, reasoning that because
`ParentIndexNumber` is in that copy list and `IndexNumber` is not, a
filename-parsed parent index would block an OPF one. Both halves were wrong
and no fixture was built:

* **Nothing can conflict with it.** No provider in the tree sets
  `ParentIndexNumber` on a Book. `OpfReader` maps `calibre:series_index` to
  `IndexNumber`; `ComicInfoReader` maps `ComicInfo/Number` to `IndexNumber`
  and never reads `ComicInfo/Volume` — a real ComicRack field Jellyfin
  ignores entirely; `ComicBookInfoProvider` maps `Issue` to `IndexNumber` and
  deserializes `Volume` without using it. `BookResolver` is the only writer.
* **The asymmetry is not real either.** `RefreshMetadata` backfills the
  item's own values into `temp` after the providers run
  (`MergeData(metadata, temp, [], false, false)`), so every field the
  providers left alone survives whether or not it was in the copy list.
  Measured: `Adrift v02 c015.epub` comes back `ParentIndexNumber` 2 and
  `IndexNumber` 15, and `IndexNumber` is not copied.

The general rule that came out of it is worth more than the fixture would
have been: **first writer into `temp` wins**, providers run before the
backfill, so a provider value always beats a resolver value and a resolver
value survives only where no provider spoke.

# Audio streams

Raised with the coverage plan of 2026-12. Before this, every audio track in
the library was one of four channel counts (1, 2, 6, 8), one of two sample
rates (44.1 and 48 kHz) and, where it had a bit depth at all, 16 or 24. A
track was declared by **channel count**, and `-ac N` turned the count into
ffmpeg's default layout for it — so the library could not express a layout
that is not the default, and did not know that four of its own 5.1 files
were not 5.1.

Everything about the *server* below is **read from source, not yet
measured** against a running Jellyfin; each section ends with what to
measure. Everything about the *files* was measured with ffmpeg 9.1 and
jellyfin-ffmpeg 7.1.1 and is
re-checked by `verify` on every build.

## 28. A channel count cannot name a layout — FIXED

Six channels are 5.1, 5.1(side), 6.0 or hexagonal; seven are 6.1, 6.1(back)
or 7.0; eight are 7.1, 7.1(wide) or 7.1(wide-side). A client that draws
"5.1" from `Channels: 6`, or a server that downmixes by count, is wrong on
every one but the first, and the library had none of the others.

Two things in the server make the layout worth having as a fixture rather
than a curiosity:

* **`ParseChannelLayout` cuts at the first `(`.** `ProbeResultNormalizer`
  stores `5.1(side)` as `5.1`, `5.0(side)` as `5.0`, `6.1(back)` as `6.1`
  and `7.1(wide)` as `7.1`. So the back/side distinction never reaches a
  client, and `MediaStream.DisplayTitle` — which prints the layout,
  first letter upper-cased, or `"<n> ch"` when there is none — shows the
  same "5.1" for both.
* **The downmix filters are keyed on that stripped string.**
  `DownMixAlgorithmsHelper.AlgorithmFilterStrings` maps (algorithm, layout)
  to a `pan` filter that addresses channels *by index*. A `6.1(back)` (FL FR
  FC LFE **BL BR BC**) gets the `6.1` (FL FR FC LFE **BC SL SR**) filter and
  a `7.1(wide)` (… **FLC FRC**) gets the `7.1` (… **SL SR**) one. That only
  happens with a non-default `DownMixStereoAlgorithm`; the default, `None`,
  passes `-ac 2` and leaves the downmix to ffmpeg, which knows the real
  layout. `InferChannelLayout` guesses a layout from the count, but only for
  a stream with **no** layout — here that is PCM in Matroska, all of it
  stereo — so no fixture reaches an ambiguous guess.

**And the encoders do not all write what they are given.** Measured by
encoding each layout with `-ch_layout` and probing the result:

| Encoder | Accepts and reads back as itself | Accepts, but writes something else | Refuses |
|---|---|---|---|
| `aac` | mono stereo 2.1 3.0 3.0(back) 4.0 quad 5.0 5.1 7.1 | quad(side)→quad, 5.0(side)→5.0, 5.1(side)→5.1, 6.0→hexagonal, 6.1→6.1(back), 7.1(wide-side)→7.1(wide); and see below | — |
| `ac3`, `eac3` | mono stereo 2.1 3.0 3.0(back) 4.0 quad(side) 5.0(side) 5.1(side) | quad→quad(side), 5.0→5.0(side), **5.1→5.1(side)** | everything past six channels |
| `truehd` | mono stereo 2.1 3.0 4.0 5.0(side) 5.1(side) | — | 5.1, 5.0, quad, 3.0(back), everything past six |
| `dca` | mono stereo quad(side) 5.0(side) 5.1(side) | — | 2.1, 3.0, 4.0, quad, 5.0, 5.1, past six |
| `alac` | mono stereo 3.0 4.0 5.0 5.1 6.1(back) 7.1(wide) | — | the rest, including 7.1 |
| `libopus` | mono stereo 3.0 quad 5.0 5.1 6.1 7.1 | — | the rest (one layout per count, mapping family 1) |
| `flac` | all twenty tried, including 6.0 and 7.1(wide-side) | — | — |
| `mp2`, `libmp3lame`, `wmav2` | mono stereo | — | the rest |

**The AAC row depends on which ffmpeg encoded the file.** ffmpeg 9.1's
encoder also round-trips hexagonal, 6.1(back), 7.0 and 7.1(wide).
jellyfin-ffmpeg 7.1.1's — the one the server ships, and the one this
library has to be buildable with — writes those four, and every remapped
layout in the middle column, so that **both** ffprobes report the layout as
`unknown`; files from the 9.1 encoder probe correctly under either. So AAC is
held to the layouts both agree on, and FLAC carries the rest. Every other
row was the same on both.

`libvorbis` (mono stereo 3.0 quad 5.0 5.1 6.1 7.1; 2.1 comes back 3.0, 4.0
as quad) was measured on 7.1.1 only, Homebrew's 9.1 lacking it; `libfdk_aac`
is in neither, and its row is restated from AAC and says so. Sample rates and
bit depths below were identical on both. PCM takes any layout, and whether it survives is the container's
business: in Matroska ffprobe reports **no layout at all** for PCM, and WMA
v2 has none in any container.

So the library was already wrong about itself: `a-ac3-51`, `a-eac3-51`,
`a-dts-51` and `a-truehd-51` were built with `-ac 6` and are 5.1(side), and
nothing checked.

**What shipped.** `recipes.Audio` gained `layout`, named with ffmpeg's own
spelling and checked against `recipes.LAYOUTS` (restated from
`ffmpeg -layouts`); `channels` is derived from it. A track built from a
count alone still works and resolves through `recipes.default_layout` to
what that encoder would have written for `-ac N`, which is why
`Audio(encoder="ac3", channels=6)` is now honestly 5.1(side). `MAX_CHANNELS`
became `ENCODER_LAYOUTS`, the "reads back as itself" column above, and
`generate.channel_limit` refuses anything outside it before ffmpeg runs.
`generate` now passes `-ch_layout`, never `-ac`, generates the source in the
track's own layout, and gives every channel its own note by walking the
layout (the LFE gets a low A) — which reproduces the old per-count pitch
tables exactly. `verify` compares ffprobe's `channel_layout`, expecting none
where `verify.layout_recorded` says the container drops it.

Twenty-two fixtures in `Test Media/Channel Layouts/`: 2.1, 3.0, quad
against 4.0, 5.0 against 5.0(side), the **FLAC 5.1 / 5.1(side) pair** that
differ in nothing but BL/BR against SL/SR and arrive as the same string,
hexagonal and 6.0, 6.1 against 6.1(back), and 7.1(wide) in FLAC and ALAC.
Every parenthetical layout has a twin it collides with once stripped;
`test_audio_streams.py` holds that.

**Measured** on a source build of master `4ed6ac128a` (reports 13.0.0),
with jellyfin-ffmpeg 7.1.1:

| Fixture | `ChannelLayout` | `Channels` | `DisplayTitle` |
|---|---|---|---|
| AAC 2.1 · AC-3 2.1 | `2.1` | 3 | `English - AAC - 2.1` · `English - Dolby Digital - 2.1` |
| AAC 3.0 · AC-3 3.0 · Opus 3.0 | `3.0` | 3 | `… - 3.0` |
| AAC Quad | `quad` | 4 | `English - AAC - Quad` |
| AC-3 4.0 · FLAC 4.0 | `4.0` | 4 | `… - 4.0` |
| AAC 5.0 · Opus 5.0 | `5.0` | 5 | `… - 5.0` |
| AC-3 5.0(side) · E-AC-3 5.0(side) | **`5.0`** | 5 | `… - 5.0` |
| FLAC 5.1 (back) · FLAC 5.1 (side) | **`5.1`** both | 6 | `English - FLAC - 5.1` both |
| FLAC Hexagonal | `hexagonal` | 6 | `English - FLAC - Hexagonal` |
| FLAC 6.0 | `6.0` | 6 | `English - FLAC - 6.0` |
| FLAC 6.1 · FLAC 6.1(back) · Opus 6.1 | **`6.1`** all three | 7 | `… - 6.1` |
| FLAC 7.1(wide) · ALAC 7.1(wide) · Opus 7.1 | **`7.1`** all three | 8 | `… - 7.1` (ALAC adds `- Default`) |
| `Audio Codecs/` AC-3, E-AC-3, DTS, TrueHD 5.1 (files are 5.1(side)) | `5.1` | 6 | `… - 5.1` |

The FLAC 5.1 pair is **indistinguishable through the API**: every field of
the two audio `MediaStream`s is identical, `BitRate` included, so only the
item's name tells them apart.

**The RFC 7845 downmix, measured instead of listened to.** On a throwaway
server with `DownMixStereoAlgorithm` set to `Rfc7845`, a PlaybackInfo for a
stereo HLS/AAC profile produced these ffmpeg audio filters (server log):

| Fixture | Filter |
|---|---|
| FLAC 6.1(back), FLAC 6.1 | the same `6.1` `pan` filter |
| FLAC 7.1(wide) | the `7.1` `pan` filter |
| FLAC 5.1 (side) | the `5.1` one; AC-3 5.0(side) the `5.0` one; AAC Quad `quad`; Opus 3.0 `3.0` |
| FLAC Hexagonal, FLAC 6.0 | none — `-ac 2`, as with the default algorithm |

The transcoded segments were then decoded and each source channel's own
tone measured in L and R with a single-bin DFT (gain relative to the
source; the server also appends `volume=2`):

| 6.1(back) channel | FL | FR | FC | LFE | BL | **BR** | BC |
|---|---|---|---|---|---|---|---|
| `Rfc7845` L / R | 0.91 / 0 | 0 / 0.91 | 0.64 / 0.64 | 0.64 / 0.64 | 0.56 / 0.56 | **0.79 / 0.46** | 0.46 / 0.79 |
| default (`-ac 2`) L / R | 0.69 / 0 | 0 / 0.69 | 0.49 / 0.49 | 0 / 0 | 0.49 / 0 | 0 / 0.49 | 0.34 / 0.34 |

So the 6.1(back) file is mixed as though it were 6.1: the back-left goes
equally to both sides (as a back-centre), the back-centre leans right (as a
right surround), and the **back-right lands mostly in the left channel**
(as a left surround). FLAC 6.1, its correctly-labelled twin, gives the same
numbers for FL FR FC LFE BC SL SR, which is what the filter was written for.

| 7.1(wide) channel | FL | FR | FC | LFE | BL | BR | FLC | FRC |
|---|---|---|---|---|---|---|---|---|
| `Rfc7845` L / R | 0.78 / 0 | 0 / 0.78 | 0.55 / 0.55 | 0.55 / 0.55 | 0.67 / 0.39 | 0.39 / 0.67 | 0.67 / 0.39 | 0.39 / 0.67 |
| default (`-ac 2`) L / R | 0.59 / 0 | 0 / 0.59 | 0.41 / 0.41 | 0 / 0 | 0.41 / 0 | 0 / 0.41 | 0.59 / 0 | 0 / 0.59 |

For 7.1(wide) nothing lands on the wrong side: FLC/FRC are mixed at the
side-surround weight, with the 0.39 cross-feed the RFC gives a surround,
where ffmpeg's own downmix puts them on their own side at full front weight.
A listening test was not done; these are the levels it would hear.

## 29. Every file ran at 44.1 or 48 kHz — FIXED

`StreamBuilder` turns a failed `AudioSampleRate` profile condition into
`TranscodeReason.AudioSampleRateNotSupported`, and the library had no file
on which that condition could fail in either direction: nothing low enough
for a client that cannot play under 44.1, nothing high enough for one capped
at 48.

One encoder needs its own rule. **libopus accepts 8, 12, 16 and 24 kHz, and
the result probes as 48000 every time** — an Opus stream always decodes at
48 kHz, and the input rate lives only in the header. A recipe asking for
8 kHz Opus would be a file claiming a rate no reader can see, so
`recipes.ENCODER_RATES` lists 48000 alone for it.

**What shipped.** `ENCODER_RATES` for every encoder that restricts its rate
(`ffmpeg -h encoder=`), checked by `channel_limit`; `verify` compares the
probed `sample_rate`. Twelve fixtures in `Test Media/Sample Rates/`: AAC at
8, 11.025, 16 and 22.05 kHz, MP3 at 22.05, MP2 and AC-3 at 32, FLAC at
88.2, 96 and 192, and 24-bit PCM at 96 and 192. 192 kHz is `standard` only;
`minimal` carries 22.05 and 96.

**Measured** on a source build of master `4ed6ac128a` (reports 13.0.0).
`SampleRate` is the file's rate on every fixture: 8000, 11025, 16000,
22050 (AAC and MP3), 32000 (MP2 and AC-3), 88200, 96000 (FLAC and PCM) and
192000 (FLAC and PCM).

**A codec-profile audio condition is skipped unless the client names the
track.** Every track in `Test Media/` is muxed with its `default`
disposition off, and for a user with `PlayDefaultAudioTrack` on (the
default) and no audio-language preference, `StreamBuilder` narrows its
candidate audio streams to the default-flagged ones — finds none — and so
never applies the `VideoAudio` conditions to the direct-play decision. The failure is logged and lands in the stream's
`DirectPlayErrors`, and the item still comes back **DirectPlay with no
reason**. Passing `AudioStreamIndex` with `MediaSourceId` in the PlaybackInfo
body makes the condition count; the ALAC fixtures, whose `.mp4` track *is*
flagged default, fail it without either. Under those pinned requests, with a
`VideoAudio` codec profile on a stereo HLS/AAC client:

| Profile | `AudioSampleRateNotSupported` on |
|---|---|
| `AudioSampleRate` ≤ 48000 | FLAC 88.2, 96 and 192 kHz; PCM 96 and 192 kHz — nothing else |
| `AudioSampleRate` ≥ 44100 | AAC 8, 11.025, 16 and 22.05 kHz; MP3 22.05 kHz; **and MP2 and AC-3 at 32 kHz** |

The 32 kHz pair was missing from the prediction, which is the prediction's
fault: 32000 is under 44100. (Where the source codec cannot be copied into
the HLS/AAC output, `AudioCodecNotSupported` comes back alongside it.)

## 30. Bit depth was 16 or 24, and never what it looked like — FIXED

Jellyfin's `BitDepth` is ffprobe's `bits_per_sample`, falling back to
`bits_per_raw_sample` — so it is the depth the codec reports, not the
sample format. The two disagree exactly where a client is likely to guess:

* **FLAC and ALAC from a float source are 24-bit.** ffmpeg picks the
  encoder's 32-bit sample format (`s32` / `s32p`) and writes 24 bits into
  it. A 32-bit FLAC needs `-strict -2`; a 16-bit one needs `-sample_fmt s16`.
  So `a-flac-stereo` and `a-alac` were 24-bit all along, and the CD-depth
  case did not exist.
* **TrueHD always probes 24**, whatever sample format it was given.
* **`pcm_f32le` is BitDepth 32** — the same number as `pcm_s32le`. Nothing
  in `MediaStream` says float except the codec name.
* Lossy codecs have no bit depth at all; `BitDepth` is null.

**What shipped.** `Audio.sample_fmt`, passed as `-sample_fmt` and checked
against `recipes.ENCODER_SAMPLE_FMTS`; `Audio.bit_depth`, the depth Jellyfin
should report; and `verify.probed_bit_depth`, which restates the
normaliser's two-field rule and is compared on every track — including
"none" for lossy ones. Five fixtures in `Test Media/Bit Depths/`: 8-bit
unsigned, 32-bit integer and 32-bit float PCM, and 16-bit FLAC and ALAC as
the counterparts of the 24-bit ones already in `Audio Codecs/`.

**Measured** on a source build of master `4ed6ac128a` (reports 13.0.0):
`BitDepth` is 8 for `pcm_u8`, 16 for the 16-bit FLAC and ALAC and
`pcm_s16le`, 24 for the float-sourced FLAC and ALAC, TrueHD and
`pcm_s24le`, **32 for both `pcm_s32le` and `pcm_f32le`**, and null on every
lossy track (AAC, AC-3, E-AC-3, DTS, MP2, MP3, Opus, Vorbis).

Under an `AudioBitDepth` ≤ 24 condition (stream pinned, as in §29) the
answer depends on `IsRequired`, because a null `BitDepth` fails a required
condition and passes an optional one:

| `IsRequired` | `AudioBitDepthNotSupported` on |
|---|---|
| `false` | PCM 32-bit integer and PCM 32-bit float — nothing else |
| `true` | those two **and every lossy track in the library** |

So a client that marks its bit-depth limit required transcodes every AAC,
AC-3, MP3 and Opus file it is handed, which is worth knowing before
writing one.

---

## Working on these

Read `CLAUDE.md` first — the invariants there all apply, in particular:
nothing may depend on wall-clock time or `hash()`, no new dependencies, and
`verify` must actually re-probe rather than trust that the build exited 0.
**The NFO invariant is the one exception, and only for Books** — see item 6:
the server has no Book NFO parser, so there is nothing there to write to.

Jellyfin's own resolvers are at `../jellyfin/`:
`Emby.Server.Implementations/Library/Resolvers/Books/BookResolver.cs`,
`Emby.Naming/Book/`, `Emby.Naming/AudioBook/`, and
`MediaBrowser.Providers/Books/` for every metadata provider named above.
When in doubt about what Jellyfin accepts, read it there rather than
guessing.
