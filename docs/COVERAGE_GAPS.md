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

---

# Video streams

Raised with the PR 5 plan. Before it the matrix had 4:2:0 at 8 and 10 bit,
one 4:2:2 file at each depth, nothing rotated, every file constant frame
rate, every size even, and `verify` read back neither the pixel format nor
any colour tag. The server side is `ProbeResultNormalizer` (what lands in
`MediaStream`) and `StreamBuilder`/`ConditionProcessor` (which of those
fields a device profile can refuse).

Everything below about the **server** was measured on a source build of
master `4ed6ac128a` (reports 13.0.0) running jellyfin-ffmpeg 7.1.1, against a
`--fresh` scan of a library built at the standard tier for Test Media.
Nothing here was measured on 10.11. Everything about the **files** was
measured with ffprobe and is enforced by `verify`.

## 24. Every file had the same pixel format, more or less — FIXED

A client that matches on codec name alone direct-plays a 4:4:4 H.264 and
fails, and nothing here could show it. There is no `PixelFormat` condition in
`ConditionProcessor` at all, so `VideoProfile` and `VideoBitDepth` are the
only fields a client can refuse these by.

**What shipped.** A `Pixel Formats` group: `p-h264-444` (High 4:4:4
Predictive), `p-h264-gray` (4:0:0), `p-h264-fullrange`, `p-hevc-422-10`,
`p-hevc-444-10`, `p-hevc-main12`, `p-av1-10`, `p-vp9-profile2`,
`p-vp9-alpha`, `p-prores-4444`. The three H.264 files are minimal; the rest
are standard. `Video.probed_pix_fmt` and `probed_profile` say what ffprobe
reports where it is not what was encoded, and `verify` now compares the pixel
format of **every** video recipe, not only these.

What probing found, each a different shape from the plan's table:

* **libx265 reports all three RExt files as profile `Rext`.** 4:2:2 10-bit,
  4:4:4 10-bit and 12-bit 4:2:0 are one string to the server.
* **H.264 monochrome is invisible.** libx264 writes `chroma_format_idc 0`
  and forces the full-range flag; ffprobe says `yuvj420p`, `pc`, High —
  identical to the full-range file. `verify` reads the SPS with
  `trace_headers` instead.
* **VP9 alpha is not in the pixel format.** WebM stores it in
  BlockAdditional; ffprobe says `yuv420p` and the track carries
  `alpha_mode=1`, which is what `verify` checks.
* **ProRes 4444 decodes as `yuva444p12le`** from a 10-bit encode.

**Measured.** `MediaStreams[0]` for the ten:

| Fixture | `PixelFormat` | `Profile` | `BitDepth` |
| --- | --- | --- | --- |
| `p-h264-444` | `yuv444p` | High 4:4:4 Predictive | 8 |
| `p-h264-gray` | `yuvj420p` | High | 8 |
| `p-h264-fullrange` | `yuvj420p` | High | 8 |
| `p-hevc-422-10` | `yuv422p10le` | Rext | **null** |
| `p-hevc-444-10` | `yuv444p10le` | Rext | 10 |
| `p-hevc-main12` | `yuv420p12le` | Rext | 12 |
| `p-av1-10` | `yuv420p10le` | Main | 10 |
| `p-vp9-profile2` | `yuv420p10le` | Profile 2 | 10 |
| `p-vp9-alpha` | `yuv420p` | Profile 0 | 8 |
| `p-prores-4444` | `yuva444p12le` | 4444 | 12 |

`p-hevc-422-10`'s `BitDepth` is null, as the source said: ffprobe gives HEVC
no `bits_per_raw_sample` and the normalizer's pixel-format fallback names only
the 4:2:0 and 4:4:4 forms. Monochrome and full range really are identical on
the server, and neither says so: **`ColorRange` is null on every stream in
the library**, because `ProbeResultNormalizer` sets it and
`MediaStreamRepository` has no column for it, so it never survives the scan.
`PixelFormat` `yuvj420p` is the only trace of either.

`PlaybackInfo` with a direct-play profile for every codec here and one codec
profile each (the video transcode reasons, from the `TranscodingUrl`):

| Fixture | H.264 `VideoProfile` = high | HEVC `VideoProfile` = main\|main 10 | `VideoBitDepth` ≤ 8 | the same, `IsRequired` |
| --- | --- | --- | --- | --- |
| `p-h264-444`, `z-odd-444` | VideoProfileNotSupported | direct play | direct play | direct play |
| `p-h264-gray`, `p-h264-fullrange` | direct play | direct play | direct play | direct play |
| `p-hevc-422-10` | — | VideoProfileNotSupported | **direct play** | VideoBitDepthNotSupported |
| `p-hevc-444-10`, `p-hevc-main12` | — | VideoProfileNotSupported | VideoBitDepthNotSupported | VideoBitDepthNotSupported |
| `p-av1-10`, `p-vp9-profile2`, `p-prores-4444` | — | — | VideoBitDepthNotSupported | VideoBitDepthNotSupported |
| `p-vp9-alpha` | — | — | direct play | direct play |

A dash is a codec the condition does not name; those direct-play under it.
So a "bit depth ≤ 8" client direct-plays the 10-bit 4:2:2 HEVC unless it
marks the condition required — measured, not inferred — and only the
`Rext` profile string catches it otherwise. Nothing a profile can say
refuses the monochrome file or the alpha in VP9.

## 25. Nothing was rotated, and nothing had a variable frame rate — FIXED

Rotation is the commonest property of real home video and every file here
was upright. Every file was constant frame rate.

**What shipped.**

* **Rotation**: `o-rot90`, `o-rot180`, `o-rot270`, `o-mirror` and an
  unrotated 720x1280 `o-portrait` control in a `Rotation` group (MP4), and
  the same five as `.mov` phone footage in `Home Videos/2021 Phone/`. The
  spelling that works is `-noautorotate -display_rotation N
  [-display_hflip]` as input options; without `-noautorotate` ffmpeg bakes
  the turn into the pixels and drops the matrix, and `-metadata rotate=` is
  ignored. The picture is drawn turned back the other way, so it is upright
  only in a player that applies the matrix.
* **VFR**: `f-vfr-mp4` and `f-vfr-mkv`, three 7-second segments at 24, 30
  and 60 fps through `concat` and `-fps_mode passthrough`. Both files really
  are VFR; `verify` counts frames per segment window to prove it.
* **Frame sizes**: `z-odd-444` (1279x719, 4:4:4, since libx264 refuses an
  odd 4:2:0 frame) and `z-1918x1080`. `testsrc2` silently rounds an odd size
  down, so odd frames are drawn larger and scaled.

Two things probing found:

* **ffprobe cannot tell a mirror from a half turn.** Its `rotation` for a
  pure horizontal mirror is **-180**, the same as for 180. Only the display
  matrix differs, so `verify` checks the matrix entries against a measured
  table. `ProbeResultNormalizer` copies `rotation` and nothing else, and the
  server reports both as `Rotation -180` (measured), so a client that turns
  the picture by `Rotation` shows the mirrored file upside down.
* **Matroska hides VFR.** ffprobe reports the MKV as 24/24; the MP4 as
  `r_frame_rate` 24 against an average of about 37.9 (jellyfin-ffprobe 7.1;
  9.1 says 120 for the first). `StreamBuilder` conditions on
  `ReferenceFrameRate`, the average.

**Measured.** `Rotation`, identical in Test Media (Movie) and in
`Home Videos/2021 Phone/` (Video): `o-rot90` **90**, `o-rot180` **-180**,
`o-rot270` **-90**, `o-mirror` **-180**, `o-portrait` absent (null, 720x1280).
The mirror really does come back as a half turn; `Width`/`Height` stay the
coded 1280x720 on every rotated file. A `VideoRotation Equals 0` condition
gives `VideoRotationNotSupported` on the four rotated files and direct-plays
the portrait control. Marked `IsRequired`, it refuses **every** file in the
library, the control included: an unrotated file has `Rotation` null, not 0.

VFR: `f-vfr-mp4` `RealFrameRate` 24, `AverageFrameRate` and
`ReferenceFrameRate` 37.90974; `f-vfr-mkv` 24 / 24 / 24. `z-odd-444` comes
back 1279x719, `IsAnamorphic` false, profile High 4:4:4 Predictive;
`z-1918x1080` 1918x1080, `IsAnamorphic` false.

## 26. Seeking and colour tagging were never stressed — FIXED

Every file had a 2-second GOP and a Cues index, and colour tags were never
read back.

**What shipped.**

* `k-long-gop` (standard): a 600-frame GOP on a 60-second clip with
  scene-cut detection off. `verify` checks every keyframe gap is exactly 600.
* `k-no-cues`: Matroska with the Cues element and its SeekHead entry voided
  in place by `generate.strip_cues`. ffmpeg's own routes (`-live 1`, a pipe)
  also drop the duration. `verify` walks the EBML itself.
* `k-hevc-open-gop` and `k-hevc-closed-gop`. **The plan had this backwards:**
  libx265 writes open GOPs by default, so every HEVC file here already had
  CRA keyframes and the missing case was the closed one. `verify` reads NAL
  types with `trace_headers`.
* `h-untagged`, `h-bt601-hd` (BT.601 on a 1080p frame) and `h-hdr10-bare`
  (PQ with neither a mastering-display nor a content-light SEI; plain
  `hdr10=1` would still emit the latter). `verify` now checks primaries,
  transfer and matrix on every recipe that declares them, including the HDR
  ones, and the presence or absence of the static metadata.

**A bug this found in an existing fixture.** `h-sdr-bt709` set
`-color_primaries`/`-color_trc`/`-colorspace` as output options, and from a
filtergraph ffmpeg honours only `-colorspace`: the file has been
`unknown/unknown/bt709` since the first commit. It now goes through
`setparams` and is fully tagged. Note also that libx264 writes no colour
description unless asked, so most of the matrix was always untagged;
`h-untagged` is the one that says so.

**Measured.**

* `h-hdr10-bare` comes back `VideoRange` HDR, `VideoRangeType` **HDR10**,
  bt2020nc / bt2020 / smpte2084 — the same as `h-hdr10`. The missing static
  metadata is invisible to the server.
* `h-untagged`: `ColorSpace`, `ColorPrimaries` and `ColorTransfer` all null.
  `h-bt601-hd`: all three `smpte170m`, on a 1920x1080 stream.
* `h-sdr-bt709` now probes fully tagged: bt709 / bt709 / bt709.
* `k-no-cues`: `RunTimeTicks` 300210000 (30.02 s, the full duration). A
  progressive `stream.mkv` at `startTimeTicks` 15 s, both transcoded
  (`libx264`) and remuxed (`-codec:v copy`), starts ffmpeg with
  `-ss 00:00:15.000` before the input and returns 16.1 s of output — the
  same as the cued `Containers/Matroska` control gives for its own last
  5 s. The missing index costs nothing that shows.
* `k-long-gop` trickplay, generated during the scan on a throwaway server
  with the default 10-second interval: **6** thumbnails for 60 s, all six
  different. The default `TrickplayOptions.EnableKeyFrameOnlyExtraction` is
  false, so ffmpeg decodes every frame and the GOP does not matter. With it
  switched **on** the same file gives **5** thumbnails, and only two
  distinct pictures: three copies of the frame at 0 s and two of the frame
  at 25 s (`-skip_frame nokey` leaves only the keyframes at 0, 25 and 50 s
  for `fps=0.1` to pick from). That is the setting this fixture catches.

## 27. No program streams, no DVD — FIXED

No `.vob`, `.mpg`, `.m4v` or `.mts` anywhere, all of which are in
`NamingOptions.VideoFileExtensions`, and no MPEG-1 video.

**What shipped.** `c-vob` (MPEG-2, AC-3 and a VobSub in the `vob` muxer),
`c-mpg` (MPEG-1 video and MP2 in the `mpeg` muxer), `c-m4v` (`ipod` muxer,
`M4V ` brand) and `c-mts`, all minimal. `MUXERS` learned the four.

**The `VIDEO_TS` stretch shipped too, because the server needs no IFO.**
Read from source: `IsDvdDirectory` wants a folder named `VIDEO_TS` holding a
`.vob`, and `MediaEncoder.GetPrimaryPlaylistVobFiles` picks what plays from
the filenames alone — it drops `VIDEO_TS.VOB` and `*_0.VOB` as menus, then
groups by `RightPart('_')`. That is the text after the **last** underscore,
which for `VTS_01_2` is `2`: the segment number, not the title set. With no
VOB over 900 MB it keeps the group of the first file, so the playlist is
every title set's first segment. `Test Media/DVD Folder Rip (2020)/VIDEO_TS/`
is shaped to expose it: `VTS_01_1` and `VTS_01_2` (10 s each, the main
title), `VTS_02_1` (6 s, a bonus), and two menus that must never play, each
labelled on screen. A disc player plays 20 s of title 1; the server plays
16 s, the second half of it labelled "Title 2" (measured below). The
other branch — any VOB of at least 900 MiB, compared as `900 * 1024 * 1024`
bytes against the file's length — has the same shape: it collects every
title's segments whose *numbers* match those of the big VOBs. It has its own
fixture, below. The NFO is
`VIDEO_TS/VIDEO_TS.nfo`, the first path `MovieNfoSaver` checks for a DVD.
`test_video_streams.py` restates the rule and asserts the fixture still
separates the two answers.

**Measured.** `DVD Folder Rip` resolves as one `Movie`, `VideoType` **Dvd**,
`Path` the folder above `VIDEO_TS`, `Container` `mpeg`, `RunTimeTicks`
160313340 — **16.03 s**, the wrong playlist's length, not title 1's 20 s.
Its streams are mpeg2video 720x480 and ac3; no subtitle. `PlaybackInfo`
returns one media source with `SupportsDirectPlay` and
`SupportsDirectStream` **false** even under a profile that lists `mpeg`,
`mpeg2video` and `ac3` for direct play (the `TranscodingUrl` says
`VideoCodecNotSupported,AudioCodecNotSupported`), so a DVD folder is always
transcoded. Requesting the HLS stream wrote this concat list and fed it to
ffmpeg with `-f concat`:

```
file '…/VIDEO_TS/VTS_01_1.VOB'
duration 10.015334
file '…/VIDEO_TS/VTS_02_1.VOB'
duration 6.016
```

ffmpeg reported `Duration: 00:00:16.03` and exited 0. `VTS_01_2.VOB` was
never opened and neither menu was in the list — the source reading was right
in every part.

**The 900 MiB branch.** `Test Media/DVD Big Title Rip (2020)/VIDEO_TS/`,
standard tier. On a real disc the big VOB is almost always segment 1, since
authoring splits a title at 1 GiB, and then this branch returns the same
playlist as the fallback — nothing observable says which one ran. So the one
big file here is title 1's **second** segment: `VTS_01_1` (30 s),
`VTS_01_2` (840 s of constant-rate MPEG-2 at 9 Mb/s, 977,117,184 bytes =
931.9 MiB, real content rather than padding or a sparse file), `VTS_02_1`
(6 s) and `VTS_02_2` (4 s). The three answers have three runtimes: a disc
player plays title 1, 870 s; the fallback would play `VTS_01_1` +
`VTS_02_1`, 36 s; the big-title branch picks group `2` and plays `VTS_01_2`
+ `VTS_02_2`, 844 s. `verify` checks the size as well as the probe, because
one byte short and the server takes the other branch;
`test_video_streams.py` restates the threshold on both sides of it.

**Measured** on the same build, against a library holding only the two
rips: `RunTimeTicks` **844.02 s**, and the HLS transcode's concat list is

```
file '…/VIDEO_TS/VTS_01_2.VOB'
duration 840.011167
file '…/VIDEO_TS/VTS_02_2.VOB'
duration 4.009334
```

— 281 segments, 844.02 s of playlist. Title 1's first 30 s and the whole of
title 2's first segment never play, and title 2's tail plays as the end of
the film: the grouping-by-segment bug, through the branch the 16 s fixture
cannot reach.

The loose containers: `c-vob` `Container` `mpeg`, mpeg2video 720x480
(`IsAnamorphic` true, 4:3) + ac3 + a `DVDSUB` subtitle; `c-mpg` `mpeg`,
mpeg1video 352x240 + mp2, with `RealFrameRate` **59.94** against an
`AverageFrameRate` of 29.97 — ffprobe's field-rate reading of MPEG-1, and
the server takes it as it comes; `c-m4v` `mov,mp4,m4a,3gp,3g2,mj2`, h264 +
aac; `c-mts` `ts`, h264 + ac3. All four direct-play under a profile that
lists their container and codecs.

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
