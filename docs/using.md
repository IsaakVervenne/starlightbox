# Use

Most pictures on this page come from the demo, with photos that are in the public domain. In your own app the bar at the bottom
is not there, and the search box searches in captions instead of titles. The pictures of videos, sources and settings show a
made-up library, because the demo has none of those.

## The map

Every photo and every video is a star. The colour says in which constellation it is.

| What you do | What happens |
|---|---|
| Turn the mouse wheel | You zoom to where the pointer is. Close by, the stars turn into photos |
| Drag | The map turns (3D) or moves (2D) |
| Drag with the right mouse button | The map moves |
| Point at a star | You see the photo, with its date, place and people |
| Click a star or photo | Its details open |
| Double-click a name | The view goes to that constellation |
| Press `1` to `4` | You change the arrangement |
| Press `R` | All stars are in view again |
| Press `Esc` | The details close |

![The view close to the constellation Beach: photos float where the stars were.](pictures/photos.webp)

## The four arrangements

The same stars, in four orders. You choose one at the top left.

### Meaning

Photos that look alike lie close together, and groups of them form constellations. This is the map that opens first. The
distance between two groups that lie far apart says little.

![The arrangement Meaning: groups of coloured stars with names such as Beach, Kitten and Orchid.](pictures/meaning.webp)

The app gives each constellation a name. When your photos have captions, the name comes from words in those. Otherwise the
app tries 455 everyday words in Immich's search and takes the one that fits best. When no word fits, you get facts, such as a
place and a year. In a test with 34 constellations, an AI agent judged 20 names right, 7 vague and 7 wrong. The names are
always in English.

Not every star is in a constellation. Constellations need 200 photos or more in the library.

### Clusters

One cloud for each value of something you choose under “Groups”: a constellation, person, city, country, camera, year and more.
Under “Subgroups” you can choose a second one, for example years within each person.

![The arrangement Clusters: a round cloud for each constellation.](pictures/clusters.webp)

### Calendar

A row for each year and a box for each month, with the photos of that month in it.

![The arrangement Calendar: rows of years, columns of months, and stars in the boxes.](pictures/calendar.webp)

### Map

The world map, with your photos where they were taken. Zoom in or click a photo with a number to see the photos at that spot.
Photos without a location are in a faint ring around the map. You can add [streets and place names](street-map.md).

![The arrangement Map: a world map with photos and the number of photos at each spot.](pictures/map.webp)

## The legend

The list on the right belongs to what the colours mean. Click a line to hide or show its stars. Hold Shift and click to see
only that one. “Show all” brings everything back.

Photos in Immich's archive are hidden until you switch on “Show archive”.

## The details of a photo

Click a star. You see the photo large, with its date, caption, place and people. “Similar photos” lights up the photos on the map
that look most like it. “Open in Immich” opens it there.

![The details of a photo of a road, at the right, next to the photos on the map.](pictures/detail.webp)

## Search

The box at the top searches in two ways.

- **While you type**, it looks for your text in the captions. If your photos have none, it finds nothing yet.
- **Press Enter**, and it searches by meaning: “best matches” are the 50 photos that fit your words best, even without
  captions. Try whole phrases, such as *boats in a harbour*. Immich does this search, with the model it already has.

![The search "boats in a harbour": the matches are bright, the rest of the map is dark.](pictures/search.webp)

“Previous” and “Next” go from match to match, and so do the up and down arrows. “Show matches” brings them all into view.

The first search can take longer than half a minute, because Immich then loads its model. Try again when the app says so.
Search by meaning does not find photos in the archive.

## Videos

A video is a star like the others. Click it, and choose “Play video” on its picture. Nothing of a video is loaded before that.
The browser plays what Immich gives. When it cannot play that format, the app says so, and you can open the video in Immich.

![The details of a video, with a play button on its picture. The picture is a drawing.](pictures/video.webp)

## Sources

Open the settings with the gear at the top left, and choose “Sources”. There you leave photos out of the map:

- a folder, album or person;
- a period;
- all videos, or all screenshots. A screenshot is recognized by its file name.

Choose “Save”. The stars disappear from your view. The choices apply to everyone who uses this installation and leave
Immich unchanged. Until a build succeeds, the server can still send the pictures. The map files still contain the dates,
places, people's names and captions. When the server loads the new map, it stops serving older maps that show those
photos. Undoing a choice can also take a new build to bring the photos back.

If you lock or delete a photo in Immich, the server normally stops sending its pictures and video within a few minutes,
even if a build fails. Caption search can still find the photo in the old map. See [Privacy and security](privacy.md)
for what stays in the browser and what happens if the server cannot check Immich.

![Sources: lists of folders, people and albums with a box to tick, and fields for a period.](pictures/sources.webp)

## Language and settings

The app is in English and Dutch. It follows your browser. You can choose another one in the settings, under “Language”.

The settings also hold how the map opens: the arrangement, the colours, the size of the stars and more. “Use current view” takes
over what you see now. These settings are kept in this browser, so your phone and computer can differ.

“Status” says when the app last looked at Immich, and whether something is wrong. “Sign out” is there too.

![The settings: how the map opens, the view, search, the status at the bottom left, and the language at the top right.](pictures/settings.webp)
