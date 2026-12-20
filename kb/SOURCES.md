# Theory library: sources and licenses

## Open Music Theory, 2nd edition (`omt2.jsonl`)

- **Work:** *Open Music Theory*, Version 2, parts 1-11 (Fundamentals; Counterpoint and Galant Schemas; Form; Diatonic Harmony, Tonicization and Modulation; Chromaticism; Jazz; Popular Music; 20th- and 21st-Century Techniques; Twelve-Tone Music; Orchestration; Rhythm and Meter). The LibreTexts copy credits it as authored, remixed and/or curated by Mark Gotham, Kyle Gullings, Chelsey Hamm, Bryn Hughes, Brian Jarvis, Megan Lavengood and John Peterson (the page's own credit line; see it for the full list of contributors). The original is at https://viva.pressbooks.pub/openmusictheory/ (Pressbooks), which blocks scripted access.
- **Where we got it:** the LibreTexts copy, https://human.libretexts.org/Bookshelves/Music/Music_Theory/Open_Music_Theory_2e_(Gotham_et_al.) , fetched 2026-12-20: 134 pages, one request every 5 seconds as that site's robots.txt asks (`scripts/fetch_libretexts.py`). Each passage links to its LibreTexts page.
- **License:** [Creative Commons Attribution-ShareAlike 4.0 International (CC BY-SA 4.0)](https://creativecommons.org/licenses/by-sa/4.0/), as stated on the pages we fetched.
- **Left out:** the front matter, the Anthology, the Workbook, the Ear Training Appendix and the back matter (exercises, score lists and appendices rather than explanations).

### What we changed (as the license asks us to say)

`scripts/build_library.py` took the article text of those pages and:

- removed images (including the equation images), scripts, interactive-example boxes and navigation,
- kept lists, the "Key Takeaways" boxes and the captions that describe the musical examples (the examples themselves are pictures and are not included, so a caption can refer to a figure you can't see in the app),
- split the text at the book's headings into passages of up to about 1,400 characters: 1,145 passages from 125 pages,
- recorded the page title, the section heading (prefixed with the book part, such as "Jazz: ...") and the public URL for each passage.

The wording is otherwise unchanged. Because the passages are adapted from CC BY-SA material, **`kb/omt2.jsonl` is licensed CC BY-SA 4.0**, and any copy of it must keep this credit and the same license. The app's own code is separate and is not covered by this license.

When the app uses a passage in an answer, it shows the page title and a link to the original under the reply. The chat prompt tells the model not to repeat the book's examples (see "No examples from the library" in `meetthemusic/prompts.py`).

## Other files in this folder

- `stopwords_snowball_en.txt`: the Snowball English stop word list, unchanged apart from a three-line header. Source: https://snowballstem.org/algorithms/english/stop.txt (BSD 3-Clause), fetched 2026-12-20.
- `omt2.vectors.npy` / `omt2.vectors.json`: one meaning vector per passage, made from `omt2.jsonl` with BAAI/bge-base-en-v1.5 by `scripts/build_embeddings.py`. They are derived from the CC BY-SA 4.0 text, so the same license and credit apply.
