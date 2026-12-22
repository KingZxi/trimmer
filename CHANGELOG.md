# Changelog

## 1.4.3 (2026-12-22)

- A part now starts and ends on exactly the pictures you saw when you pressed I and O, however it's saved.
  Before, a compressed clip started one frame late, and a smart cut left out the last one. Splitting a clip
  at the playhead no longer repeats a frame when the parts are re-encoded.
- Windows no longer puts the PC to sleep in the middle of the queue. The screen can still turn off, and a
  paused or finished queue lets it sleep as usual.
- Starting Trimmer while it's already open now shows the open window, with any files you started it with.
  A second window used to take over the first one's saved queue and open clips.
- A saved settings, queue or open clips file with a damaged byte in it no longer stops Trimmer from
  opening. It uses the previous copy, or starts fresh. A setting Trimmer doesn't know, such as a
  file type typed into the file by hand, goes back to its default instead of failing every job.
- A merge that had to leave something out now says so in the Queue and keeps the originals, even with
  Delete originals on. That's a replay that couldn't be read, or an audio track that isn't in every
  replay. Before, it said Done and could then delete them.
- A frame-exact cut that runs to the end of a video could now and then be saved with the end of its
  picture missing while the sound went on, and still say Done. ffprobe sometimes stops reading a file
  early without saying so. Trimmer now asks in a way that always gets every frame, and nothing counts
  as done, or lets an original be deleted, until its picture is checked to last to the end. Rescuing a
  damaged recording could miss footage for the same reason.
- A part that starts where the recording has no picture for a moment (the game froze, or the picture
  starts after the sound) no longer has its picture ahead of its sound when it's compressed or merged.
  When it was the only part, saving it failed.
- Replays kept as separate clips are now checked for missing frames whenever they're re-encoded. When
  their frames couldn't be matched, only their length was.
- A session with only one replay now says why nothing was saved when its name was already taken.
- A lossless trim that starts on a black or still screen no longer fails with "output starts late" when
  the same picture was already in the recording earlier.
- Trimming a few seconds from a long recording no longer asks for enough free space for all of it.
- Cancelling a smart cut while its joins were being checked left a hidden ".part" file behind.
- Auto 3, auto settings and their estimates are up to three times quicker on ffmpeg builds that measure
  with VMAF: it now uses up to 8 processor cores instead of one. The scores are the same.
- A target file size (Discord 10 MB, Share 25 MB) is now used when replays are merged frame by frame.
  It was ignored there and the merge was saved at CRF 18, usually far too big.
- Closing Trimmer while a size estimate was running could leave the window hanging for several seconds.
- Picking another ffmpeg folder in Settings asked to bring back clips "after a crash" and could add the
  waiting jobs to the Queue a second time.
- Delete now removes the selected kept part when the list of kept parts has the keyboard, as the guide
  says. Before, it took the whole clip out of the list.
- Deleting a file that was split into parts (Shift+Delete) now takes all of its parts out of the list.
- The frame step buttons and arrow keys now always move exactly one frame. At 60 fps a step sometimes
  showed the same picture again or skipped one.
- The Play button of the preview goes back to Play when a clip has played to its end, or another one is
  opened.
- Cancel and Pause now also reach the checks that read a whole long file, and a merge that is
  compressed no longer reads its replays twice for them.
- Run logs now say which Trimmer and ffmpeg made them, what each job was set to do and the whole reason a
  job failed, and they count cancelled jobs.
- Trimmer could freeze for good when a preview was closed, or another clip picked, just as its sound
  started.

## 1.4.2 (2026-12-14)

- A 10-bit (HDR) recording compressed with 10-bit off stays 10-bit no more: it's saved as plain
  8-bit video. Before, H.264 came out as "High 10", which browsers, Discord and most phones can't
  play, and H.265 as Main 10.
- Auto 2, Auto 3, auto settings and the size estimates of a trimmed clip now look at the parts
  you keep. Before, they sampled the whole recording, so menus or loading screens you cut away
  could decide the quality of the part you saved.
- Trimming a part after a recording's sound has stopped crashed the job with a Python error. It
  now says the audio stops before that part and to untick its audio tracks.
- A GPU encoder (NVENC, Quick Sync, AMF) chosen in Settings or a preset no longer turns into
  Software (CPU) when the settings are opened before Trimmer has finished checking the encoders;
  it's shown as "(not found on this PC)" instead.
- Pausing the queue (by hand or for a full screen game) also pauses the auto settings analysis and
  size estimates, which encode samples for minutes.
- A job added or retried just as the queue finished now runs, and the Start button no longer
  stays greyed out after that.
- Pressing Clear while dropped files or replays were still being read brought them back when the
  reading finished; a slower, older read could also replace a newer list.
- Smaller fixes: file names that Windows reserves (con, nul, com1...) are saved with a "_" in
  front; a hand-edited or damaged settings file can't break the preset lists or the encode
  settings; a temporary file is no longer left behind when a save is blocked; ffmpeg is stopped
  and its partial file removed if anything goes wrong while it runs; the waveform of a recording
  over 20 minutes uses far less memory; a queued auto settings job that was already analysed is
  still caught as a duplicate; checking a smart cut's joins can be paused and cancelled.
- Lossless saves of several parts (cut-outs, merges of one file's parts) no longer overlap at
  the joins. With B-frames (NVENC and x264 recordings) the last two or three pictures before
  each cut had the same times as the first ones after it, so players stuttered or jumped at
  every join and ffmpeg warned about the timestamps. The next part now starts where the last
  kept picture ends, a few hundredths of a second later.
- A file name or folder with an apostrophe in it ("Today's best.mp4", or a Windows user name
  like O'Brien) made exact cuts fall back to a full re-encode and could break the lossless audio
  cut.
- Recordings whose times don't start at 0 (MPEG-TS, some FLV) failed lossless trims or cut in
  the wrong place.
- An audio track that starts later than the picture (a mic that joined late) or has holes moved
  earlier, out of sync, when it was re-encoded, joined or mixed. Every sample now keeps its own
  time, with silence where the track had none.
- Mixing tracks or changing their volume in a lossless or exact save now cuts the sound at the
  exact frame instead of the nearest audio packet.
- Phone videos filmed upright: exact cuts always fell back to a full re-encode, and their pieces
  couldn't keep the rotation. They now cut exactly and stay upright (with ffmpeg 6.0 or newer;
  an older ffmpeg still re-encodes them).
- Odd-sized video (a 321x181 window capture, say) couldn't be compressed to H.264 or H.265. It's
  now cropped by one pixel to an even size, and a maximum height is always rounded to an even
  number.
- The global pause key did nothing in the Windows app: with PySide6 6.12 Trimmer couldn't read
  the key's message, and every Windows message raised an error inside it once a key was set.
- Exact cuts of phone videos still fell back to a full re-encode with newer ffmpeg builds, which
  refuse the option Trimmer used to read the pictures unturned.
- Lossless trims made with newer ffmpeg builds had the sound about 21 ms early: those builds
  carry the AAC start padding onto each cut piece of sound. Trimmer now measures where the sound
  really starts and delays it to match, so it lines up with any ffmpeg version.
- Delete original failed on Windows ("being used by another process") when the file had just
  been shown in the preview or a viewer, which let go of it only once Trimmer stopped waiting.

## 1.4.1 (2026-12-14)

- The update download window is roomier: the title isn't cut off, and the progress shows as
  "12.3 of 45.6 MB · 27%" under the bar instead of a percentage squeezed onto it.
- Text in number boxes (Max gap, CRF, Keyframe every, ...) starts the same distance in as in the
  drop-downs on every system; on Windows 1.4.0 it touched the left edge.
- Settings is tidier. Each page is split into headed sections (for example Files: Saving, File
  names, Trimming, Originals, Space saved), and boxes line up at the left edge instead of floating
  in the middle. The App tab is now General and comes first.
- Updates and About pages laid out again: the privacy note sits right under its box, "Last checked"
  has room beside Check now, and About shows the icon with the credits, licence and tools in a card.
- Replay merge settings: the audio search window and safety margin grey out while their box is off.

## 1.4.0 (2026-12-14)

- New: Settings > Features, to turn on only the parts of Trimmer you use. The Replay merge tab
  switch has moved there, and on a new install the tab starts off (existing settings keep it as
  it was).
- New: vibrance boost (off until turned on in Settings > Features). Makes colours more vivid, like
  NVIDIA Digital Vibrance or Vibrance GUI, whose boost doesn't show in recordings. It's a slider
  in the compression settings, so presets can carry it, with a before/after preview of the clip
  open in Clips. Used only when compressing (that clip is fully re-encoded); compressed names get
  "vibrance +40%". The conversion keeps the recording's own colour matrix and tags, so colours
  don't shift. "Keep the original if compressing would make it bigger" doesn't apply to it,
  since the original doesn't have the boost.

## 1.3.1 (2026-11-26)

- New: organise compression presets in Settings > Compression, which now shows the custom
  settings and the presets side by side. Drag presets to change the order the Clips, Replay merge
  and Queue lists show them in, and untick one to hide it from those lists without deleting it (a
  clip or merge already using it keeps it). Right-click a preset to rename it, duplicate it to
  make a variation, update it from the custom settings or delete it; double-click loads it into
  the custom settings. Hovering over a preset shows its settings in one line.
- Queue: drag jobs to change the order they run in. The Move up and Move down buttons are gone
  (they're still on the right-click menu, and Alt+Up / Alt+Down work), and Del removes the
  selected jobs.
- New: rescue a damaged recording. When a job fails because its output came out short (the
  original stops being readable partway, often after a crash or a bad spot on the drive, even
  though a player can jump past it), right-click it in the Queue and choose Rescue what can be
  read. Trimmer finds every part of the original it can still read, skips only the damaged part,
  and runs the job on the rest. The outputs are named "(rescued)", the job says which part was
  left out, and the original is kept.
- Saving a preset under a name that's already taken now asks before replacing it, instead of
  replacing it straight away.
- Renaming a preset carries over to the clips and merges that use it.
- Fixed: dragging a column divider in the Clips, Replay merge and Queue lists. The grab area was
  only a couple of pixels wide, so a near miss sorted the list instead (and in the Queue, asked
  about sorting); it's now a few pixels either side, with the resize cursor showing where it works.
  Double-clicking a divider fits the column to its contents.
- Fixed: the Queue's Settings column couldn't be resized and got squashed when another column was
  widened. Every Queue column can be dragged now, and the last one fills the space left.

## 1.3.0 (2026-11-13)

From testers' feedback as well as some of my own testing.

Thanks to @usmn-m in particular for heavily testing 1.2.0 and suggesting many of these changes, and to everyone else who tried it out and shared feedback.

- New: an optional update check. Trimmer can ask GitHub for new versions when it opens, but only if
  you say yes: the installer asks (Allow update checks, or Local features only), and the portable
  zip asks the first time it opens. A new version brings up its release notes with Install update,
  Skip this version and Don't ask again; Settings > Updates and Help > Check for updates check any
  time. Install update downloads the installer, checks it against the release's SHA256SUMS.txt,
  installs it and reopens Trimmer, waiting for the queue to finish first if it's running.
  Nothing about you, your clips or your settings is sent, and with Local features only the update
  code isn't installed at all, so Trimmer has nothing that can connect to the internet.
- New: click a column header to sort a list by it (click again to reverse): clips in Clips, sessions
  in Replay merge, and waiting jobs in the Queue. Sorting the queue changes the order jobs run in, so
  Trimmer asks first (Don't ask again turns that off; Settings > Queue turns it back on). The running
  job and finished ones stay where they are.
- New: Auto 3's quality target is a slider from 80 to 99 instead of three choices, so it can go
  lower than 90 for smaller files. Marks under it show the recommended 90, 93 (default) and 95, and
  the text beside it says what the number means. Below 90 it searches higher CRFs (with one more
  sample encode), so each step down really makes a smaller file instead of stopping at the old
  ceiling.
- New: the hand cursor over buttons, check boxes, drop-downs, tabs, sliders and sortable column
  headers, so it's clear they can be pressed. Disabled ones keep the arrow.
- New: thin dividers between columns in the Clips, Replay merge and Queue lists and their headers.

## 1.2.0 (2026-11-06)

First release on GitHub, with a Windows installer and a portable zip.

- New: the queue's details panel starts with the job's full compression settings (codec and
  encoder, quality, preset, audio, size caps, "keep the original if bigger"), and updates when
  they change, including after "Auto settings, measured" has picked its settings.
- New: Settings > Replay merge > "Show the Replay merge tab" hides the tab for anyone who only
  trims clips (it also stops watching the replay folder until the tab is shown again).
- New: run logs and crash reports older than 30 days are deleted when Trimmer starts. Settings >
  App changes the age or turns it off, and "Delete all logs now" clears them.
- New: a Help menu with Getting started (F1), the keyboard shortcuts and the OBS tips, and a Quick
  start in the README.
- New: a cleaner, bolder icon that stays sharp at taskbar sizes, the logo in the toolbar, and a
  small splash while Trimmer starts.
- Changed: Settings' long General page is now two pages: Files (output folder, names, deleting
  originals, space saved, file type, cuts, ripped audio) and App (theme, timeline previews, on
  close, ffmpeg, logs). The "already queued" and "looks already processed" warnings are on the
  Queue page.
- Changed: tidier layout. The Add files / Add folder buttons are only in the toolbar (they add to
  the tab you're on), the Replay merge session list gets more room and its list, timeline and
  options can be resized by dragging, the Clips preview and options can be resized too, the kept
  parts list only takes the room it needs, the Video column is shorter ("1080p60 h264"; the full
  details are in its tooltip), and status messages clear when you switch tabs.
- New: when Windows stops Qt's video player from loading, the preview bar says "No sound" (hover for
  why) and Logs\playback.txt has the details, instead of quietly showing a slower, silent preview.
  The release build now checks that playback loads before it's published.
- Fixed: the Windows build's preview had no sound and was slow, because a part of Qt the video
  player needs had been left out of the build.
- New: Settings > Files > Space saved > Edit sets every figure (space saved, how much smaller
  the outputs are, clips processed and the date counting started), e.g. to carry totals over.
- New: when a source is damaged partway (for example a recording cut off by a crash), the job
  still fails and keeps the original, but the footage before the damage is saved as
  "name (partial, first 1h27m13s)" instead of being thrown away.
- Fixed: a crash or power cut while Trimmer was saving could empty its settings or the space
  saved totals. Both are now written safely, and the previous copy is used if a file is damaged.
- Fixed: a stray line above the Settings tabs.
- Fixed: the installed Trimmer.exe showed a blank icon on the taskbar while running.
- Changed: the Windows build compiles its own PyInstaller launcher, which antivirus programs
  mistake for malware far less often than the shared prebuilt one.
- New: Replay merge has Deselect all, Remove and Clear right above its session list, and
  "Remove from the list" (Delete) in its right-click menu. The files stay where they are.
- New: a "↺" button at the end of every Settings row that isn't on its default puts just that
  setting back (nothing is saved until Save), and "↺ Restore default" does the same for the
  custom compression settings.
- New: an "Auto 3 (H.265, quality 93)" compression preset: measured auto quality at the balanced
  target, keeping the original if compressing would make it bigger. Existing preset lists get it
  once; deleting it afterwards sticks.
- Fixed: number boxes (such as "Keyframe every") had their text against the left edge, unlike
  the other boxes, and their labels touched them.
- Fixed: Settings > Replay merge "Match clips frame by frame" always showed as ticked, even when
  it had been turned off.
- Changed: the Settings pages scroll, so the dialog and its Save button fit on smaller screens.
- Fixed: "Original" audio rips of FLAC tracks (common in MKV recordings) failed their check,
  because the copied file still claimed the whole source's length.
- Fixed: audio rips now carry the track's name (Mic, Desktop...) on the track itself, not only
  as the file's title, so players and Trimmer show it.
- Fixed: preview sound kept playing on the old speakers or headphones after the default output
  device was switched in Windows. It now follows the change.
- Changed: footage that already has a gap in its frames (a stretch where the recording has no
  picture, e.g. when the game stalled) no longer fails the job with "output has a ...s gap in its
  frames". Trimmer checks the gap against the source: if the source has it at that place, the job
  finishes and reports it (length, where it is in the output and in the source) in the queue's
  Details, the Notes column of Clips and Replay merge, the job log and the Replay merge info
  file. A gap the source doesn't have still fails the job, as before.
- Fixed: a gap from damaged frames (they are in the file but can't be decoded, so every player
  skips them) still failed the job as "a gap that isn't in the source". Trimmer now decodes the
  source around the gap, and reports it as "damaged frames that can't be played".
- Fixed: ffmpeg could keep running (with high CPU) after Trimmer closed, most often a quality
  trial for "Auto settings, measured" / Auto 3 that was still testing a waiting clip. Cancelling
  now stops those trials at once, closing Trimmer ends every ffmpeg it started, and on Windows
  each ffmpeg is tied to Trimmer so it ends too if Trimmer crashes or is ended from Task Manager.
- New: when ffmpeg fails, the queue says why in plain words (the disk is full, the file is open
  in another program, the GPU encoder isn't available, the source is damaged...), with ffmpeg's
  own last lines below it in the job's details.
- Fixed: a crash or power cut while Trimmer was saving the waiting queue could lose it. The queue
  is now saved the same safe way as the settings.
- Changed: audio rips, video-only rips and Replay merge's separate clips from a damaged source
  also keep the footage before the damage as "(partial, first ...)", like the main video.
- Changed: when "keep the original if compressing would make it bigger" skips a compressed file
  before making it, there's no longer a name-clash question about that file.
- Changed: each saved file's length is checked more closely against what was asked for (within
  1 second, or 0.2% on long files; it was 2%, which let up to 12 seconds go missing from a
  10-minute clip unnoticed).
- Changed: Clips > Estimate size follows "keep the original if compressing would make it bigger",
  as the queue does, and no longer guesses lossless sizes: lossless clips are listed as not counted.
- Fixed: an exact Replay merge with a resolution or frame rate cap re-encoded the sound when only one
  track was chosen to mix. It is copied untouched now.

## 1.1.0 (2026-10-30)

- New: "10-bit colour" option for H.265 and AV1 compression: about 5-10% smaller at the same
  quality, with less banding. Off by default. Hardware encoders are checked before use, and file
  names and the queue show "10-bit".
- New: "Auto settings, measured" compression method. Each clip is tested with H.265, AV1 and
  H.264 at several CRFs, and the smallest that keeps the chosen quality is used. "Quality to give
  up" (0-100) sets the target (VMAF 99 down to 80; 32 = VMAF 93). The queue chooses the settings
  before it can start and shows what it picked, and how the codecs compared, in the details panel.
- New: Queue right-click > Compression > "Custom, edit first…" edits the Custom settings and applies them.
- New: Replay merge has the same "Edit…" button next to the compression preset as Clips.
- Fixed: H.265 "Target file size" compression failed ("Incomplete CU-tree stats file").
- Fixed: compressed trims that start partway into a clip (including the second part of a split)
  and "Original" audio rips of them could play with the audio late in some players. The copied
  audio kept up to a keyframe interval of sound from before the cut.
- Fixed: trims kept without re-encoding with several parts (and plain Replay merges that fall
  back to joining files) let the audio fall further behind at each join. Each part's audio is
  now cut so it stays within half an audio packet (about 11 ms) of the picture.
- Fixed: smart cut audio could be up to 17 ms early in each part.
- Fixed: trims without re-encoding from MKV files failed their check, and smart cut on MKV
  always fell back to re-encoding (and could start a frame early).
- Fixed: changing a track's volume without compressing failed.
- Fixed: the mixed audio track was 5 ms late (the limiter's delay).
- Fixed: Replay merges joined without re-encoding from replays that don't share packets let the
  sound fall 10-20 ms further behind at each join (each replay's last audio packet is played in full).

## 1.0.0 (2026-10-29)

First public release.

- Clips: preview with thumbnails and waveform, trims with any number of parts, "Split here" and
  "Save parts separately", frame-exact cuts by smart cut, audio track choice and mixing, compression
  (CRF, auto2, auto3 with a quality target, target size, lossless; H.264/H.265/AV1, NVENC/QSV/AMF),
  audio and video rips, full screen preview.
- Replay merge: overlapping OBS replays joined frame-exactly by matching packets, with a
  nothing-lost check; trim mode; watching the replay folder; never saves a compressed merge bigger
  than a plain merge (when "keep the original if bigger" is on).
- Queue: pause and resume in place, automatic pause while a game is full screen, a global pause key
  with chimes, crash recovery, safe deletion of originals only after every job that needs them is done.
- Fully offline, with a first launch guide for getting ffmpeg.
