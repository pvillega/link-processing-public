# Existing transcript sources

Use this order when an episode or video page has no usable transcript. Publisher
RSS lookup is automatic for recognized podcast pages; the remaining routes are
skill-directed discovery and can require a provider-specific adapter. Access to
episode pages, feeds and transcript bodies must use the ingestion supervisor and
ordinary isolation, URL validation and screening. A transcript on another site
is still untrusted source content.

## Podcasts

1. **Publisher and RSS feed.** Inspect the matching episode's show notes and RSS
   item for a transcript link. The standard `podcast:transcript` element supplies
   a URL, MIME type and optional language; multiple formats can coexist. The
   installed fallback checks at most two RSS feeds advertised by the episode
   page, requires a unique exact episode-page link, and tries at most two
   supported transcript files per matching feed. Title or guest similarity
   alone is insufficient. Prefer the publisher's transcript over a third party's.
   [Podcast namespace schema](https://github.com/Podcastindex-org/podcast-namespace/blob/main/podcast.xsd),
   [transcript formats](https://github.com/Podcastindex-org/podcast-namespace/blob/main/docs/examples/transcripts/transcripts.md).

2. **Metacast.** Search for the same episode and check whether a full transcript
   already exists. Its web app displays transcripts; its mobile app documents a
   complete Markdown export, including speaker names, chapters and timestamps.
   Metacast uses both publisher-provided and AI-generated transcripts. Full
   access can require Premium; its FAQ says free access shows 10%. Do not trigger
   new transcription or subscribe as part of a search for existing text.
   [Full transcript export](https://metacast.app/faqs/transcripts/can-i-copy-the-entire-transcript),
   [availability, sources and access limits](https://metacast.app/faqs/transcripts).

3. **Apple Podcasts.** Apple can supply an automatic transcript even if the
   publisher's website does not. Check the episode in Apple Podcasts on the
   owner's Mac or iPhone; this is not functionality provided by the Chrome
   bridge. The documented listener sharing operation copies at most 200 words;
   full transcript downloads are documented in the publisher's Apple Podcasts
   Connect account. Viewing a transcript therefore does not establish that we
   can export the complete episode. Do not present a partial copy as complete.
   [Apple transcript availability and downloads](https://podcasters.apple.com/support/5316-transcripts-on-apple-podcasts),
   [Mac transcript UI](https://support.apple.com/guide/podcasts/read-along-with-episode-transcripts-pode3855ee98/mac).

4. **Spotify.** Some episodes have automatic transcripts visible in Spotify's
   mobile app. Its documented VTT download is a Spotify for Creators feature
   for the show's operator, rather than a general listener export. Publishers
   can distribute Spotify transcripts through RSS, making the RSS check useful
   even when the website has no transcript. An authenticated listener account
   does not grant creator permissions.
   [Spotify transcript management and RSS distribution](https://support.spotify.com/us/creators/article/managing-episode-transcripts-on-spotify/).

5. **Transcript indexes or APIs.** Taddy distinguishes existing transcripts from
   episodes awaiting transcription. Query availability first: episode
   `taddyTranscribeStatus: COMPLETED` indicates existing text. A normal transcript
   request can instead generate a new transcript on demand. For publisher text
   only, `useOnlyPodcastProvidedTranscript: true` returns `null` when absent and
   avoids transcription credits. Access to other existing transcripts can still
   require a paid plan and credentials. Do not invoke a generation endpoint or
   consume paid credits without separate authorization.
   [Taddy existing-transcript checks and request behavior](https://taddy.org/developers/podcast-api/episode-transcripts).

## YouTube

Check YouTube's own **Show transcript** interface and available caption languages
first. YouTube documents this interface for videos with captions. A failure in
one collector is not evidence that every caption language is absent.
[YouTube transcript interface](https://support.google.com/youtube/answer/15930243?hl=en).

A different extraction site may simply retrieve the same YouTube caption tracks.
For example, `youtube-transcript-api` documents retrieval of manually created
and automatically generated subtitles; it is not an independent transcription
archive. **Inference:** switching to another caption extractor will not recover
text if the underlying video has no tracks. Independently published transcripts
or the same episode on a podcast platform remain possible alternatives, subject
to identity and completeness checks.
[Extractor's own documentation](https://github.com/jdepoix/youtube-transcript-api).

The official YouTube caption-download API requires permission to edit the video.
An ordinary signed-in viewer account does not satisfy that requirement.
[YouTube API authorization](https://developers.google.com/youtube/v3/docs/captions/download).

## Capture requirements and current targets

Automatic RSS support accepts complete existing plain-text, WebVTT, SRT and
Podcast JSON files. RSS XML and transcript parsing run in the networkless scope
worker; DTD/entities, ambiguous episode identities and incomplete/malformed
files fail closed. Screening includes original episode provenance, the matching
RSS item (including comments) and the original transcript payload. Other feed
episodes are excluded. Normal public HTTP controls apply without browser cookies;
feed/transcript redirects still require ordinary grants. A publisher with no
advertised RSS feed is reported as such, rather than triggering a guessed crawl.
An existing third-party transcript still needs an identity-checked supported
capture path; finding a search result does not establish full-text availability.

Preserve the original episode/video URL and the actual transcript-provider URL.
Record whether the transcript is publisher-provided or automatically generated
when the source identifies that fact. Preserve words and speaker labels; remove
cue timestamps and timing markup from the saved Markdown. Do not replace missing
transcripts with summaries, show notes or a generic page capture. Incomplete
transcripts must remain explicitly incomplete.
