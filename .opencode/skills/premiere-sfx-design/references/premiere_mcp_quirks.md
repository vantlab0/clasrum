# Premiere MCP (CEP bridge) quirks, Premiere 25/26

## Placing and removing
- `add_to_timeline` is an **insert**: it ripples everything after it. Use `overwrite_clip(item_id, start_seconds, audio_track_index)`.
- Overwrite on a track that already has a clip there **cuts** the earlier clip's tail (or splits it if the new clip ends inside it). Give overlapping sounds separate tracks (`plan_hits.py`).
- Start times, subclip in/out and clip durations snap to **sequence frames** (1/30 s at 30 fps). Round event − onset to the frame yourself so you know where it lands. Sub-frame audio placement isn't available.
- `add_track` / `add_tracks` fail (QE) on Premiere 26: ask the user to add empty audio tracks by hand (a spare batch of 10–20 is handy).
- Deleting: `deselect_all_clips` → `select_clips_in_range(start, end, track_index, track_type:"audio")` → check with `get_selected_clips` → `remove_selected_clips(ripple:false)`. One track at a time: selection is shared state. `select_clips_in_range` can select 0 clips silently. Verify with `get_track_info` before and after.
- `get_full_sequence_info` is usually larger than the tool output limit. The result is saved to a file: parse it with `timeline_summary.py` or jq.

## Items
- Import into a bin you own: `import_media(file_paths, target_bin=<bin node id>)`, then `get_bin_contents` (paged) or `find_project_item_by_name` for node ids.
- `create_subclip(item_id, in_seconds, out_seconds, name)` works in parallel and is the way to trim silence. `find_project_item_by_name` reports subclips as type "sequence"; they still place fine.
- `set_item_in_out` on audio items needs `media_type: 2`.
- Library paths with emoji / special characters can fail. Copy files to the project with ASCII names first.

## Levels
- `set_clip_volume(node_id, volume_db)` / `set_clips_volume(track_index, clip_indices, volume_db)` take **real dB** (0 = unity).
  - `clip_indices` = time order of clips on that track.
  - Clip Volume tops out at +15 dB.
- `add_audio_keyframes(node_id, [{time_seconds, level_db}])` writes the level on a different scale: pass **desired dB − 15**. Verify with `get_keyframes(effect "Volume", property "Level")`: 0.1778 = 0 dB, 0.0562 = −10 dB. Keyframe time is relative to the clip start on the timeline.
- `get_clip_volume(node_id)` returns dB and is how you read the user's own levels.
- The QE audio-effect catalog is empty: no clip or track effects via MCP (no limiter, EQ, compressor). Ask the user to add them. The usual one is Hard Limiter on the Mix track.

## Export / measure
- `export_sequence(output_path, preset_path)` with `get_encoder_presets(format:"WAV")` → "Waveform Audio 48kHz 16-bit". A 40 s mix exports in seconds and returns when done.
- Measure with `loudness_check.py` (ebur128 + peak windows). ffmpeg's ebur128 true peak matches Premiere's meters closely.

## Concurrency
- The user often edits the same timeline while you work: clips you placed can be deleted or moved and new tracks appear. Re-read tracks right before each batch and never rely on indices/node ids from an old snapshot.
- Save with `save_project` after a verified batch.
