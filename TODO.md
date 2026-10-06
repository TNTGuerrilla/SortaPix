# SortaPix Project To-Do & Fix List

## High Priority: Feature Breaking Bugs

- [x] **Albums Functionality**
  - [x] Implement `POST /rename_album` in `backend/api.py`.
  - [x] Implement `POST /merge_albums` in `backend/api.py`.
  - [x] Implement `POST /combine_albums` in `backend/api.py`.
  - [x] Add corresponding database update methods in `database/db.py`.
  - [x] Implement `toggleDropdown` support for albums in `static/options.js`.
- [x] **Template Consistency**
  - [x] Audit all templates (`albums.html`, `map.html`, etc.) to ensure the `media-modal` structure is present and consistent for media viewing.
  - [x] Move `media-modal` to `base.html` for global availability.
  - [x] Integrate map popups with the global media viewer.

## Medium Priority: Missing Features & Enhancements

- [x] **Search Similar Improvements**
  - [x] Improve `search_similar` backend logic to rank results by match count.
- [x] **UI/UX Polishing**
  - [x] Replace native `alert`, `confirm`, and `prompt` dialogs with custom themed modals for a consistent brand experience.
  - [x] Add "Download" button to the media viewer sidebar.
  - [x] Add "Set as Album Cover" option to media items (Scoped & with Cropper).
  - [x] Add "Set as Profile Picture" option to person items (Scoped & with Cropper).
  - [x] Fix GPS usage to show locations on the map view.

## Low Priority: Cleanup & Optimization

- [x] **Code Cleanup**
  - [x] Remove `analyzer/categorize - DeepFace (depreciated).py`.
  - [x] Remove unused `categorize - DeepFace (depreciated).pyc` in `__pycache__`.
- [x] **Optimization**
  - [x] Refactor `showPersonDetails` in `static/options.js` to handle list data directly without redundant string joins/splits.
  - [x] Implement lazy loading for the main gallery grid to improve performance with large libraries. (Centralized in base.html)

## Future QoL and Feature Ideas

- [ ] **UX, Tagging, and Customization**
  - [ ] Allow users to create custom tags and categories in the metadata panel.
  - [ ] Allow users to modify tags assigned to media items such as people, places, objects, colors, etc.
  - [ ] Allow multiple media directories to be configured and scanned.
  - [x] Allow users to review people identities and correct misidentifications on a per media item basis.
  - [x] Allow drag-and-drop single and directory media uploads.
  - [ ] Implement optional user authentication for multi-user environments with per-user media separation.
  - [ ] Implement bulk actions for media items (select multiple, delete, add to album, etc.).
  - [ ] Optional "find and remove exact duplicates". Byte-compare files before removing
        a copy, and quarantine rather than hard-delete. Exact matches only;
        near-duplicates are never removed automatically.
  - [ ] Hover cards on People and Album thumbnails showing media count, most-recent capture date (EXIF when available, falling back to file metadata), and common objects/tags.
  - [ ] Drag-to-album for media items and people.
  - [ ] "Hidden" CLI output panel inside the web UI for dev/ops visibility.
  - [ ] Inline path-validity indicator (tooltip checkmark) on Settings folder fields, validated on first use.
- [ ] **Enhanced Search and Filtering**
  - [ ] Implement advanced search filters (date range, location, tags, people).
  - [ ] Timeline slider to filter media by capture date (EXIF DateTimeOriginal preferred, file metadata as fallback).
  - [ ] Per-person face timeline showing first → most-recent capture date for each identified person, based on EXIF capture dates rather than when the file was added to the library.
  - [ ] Map view refinements: hover-preview of most recent media per cluster, zoom-on-click, optional color-coding by year or tag group.
  - [ ] Change date grouping to be based on EXIF data when available instead of file system metadata.
  - [x] Improve media viewer with next/previous navigation buttons.
  - [x] Implement Map View with GPS clustering and heatmaps.
  - [ ] Add mobile-friendly responsive design.
  - [ ] Add sorting options (date, name, size, type).
  - [ ] Implement slideshow mode in the Album viewer.
  - [ ] Implement media rating and favoriting system.
  - [ ] Add periodic face re-indexing to improve recognition over time ("Is Person A the same as Person B?" with image references).
- [ ] **Integration & Extensions**
  - [ ] Integrate Video Transcription (auto-transcribe videos, indexed for search).
  - [ ] Add Settings toggle for auto-transcription.
  - [ ] Implement AI-powered search assist (e.g., "Show me beaches with people").
  - [ ] Integrate FFMPEG for advanced video processing (e.g., format conversion, compression).
  - [x] Add Native Folder Picker for Settings (Host machine only).
  - [x] Add Tesseract Path configuration in Settings.
- [ ] **Installer**
  - [ ] Create an installer script with comprehensive UI to automate setup and dependencies.
    - [ ] Include options for custom media directories, port selection, and optional features.
    - [ ] Provide uninstaller functionality to clean up files and database entries.
    - [ ] Offer "tiered" installation options based on system capabilities (i.e. Edge device, Household PC, Workhorse Battlestation).

## Completed

- [x] Fix media viewer modal not opening on `results.html` page.
- [x] Implement Album management (Rename, Merge, Combine, Options dropdown).
- [x] Remove deprecated analyzer file.
- [x] Refactor person details metadata rendering.
- [x] Add download button to media sidebar.
- [x] Standardize gallery item HTML between static templates and WebSocket updates.
- [x] Replace native `alert`, `confirm`, and `prompt` with custom themed dialogs.
- [x] Implement "Set as Album Cover" and "Set as Profile Picture" with cropping tool.
- [x] Add person's profile picture to the header in the person profile view.
- [x] Implement centralized Lazy Loading for galleries.
- [x] Implement Next/Previous navigation in Media Viewer (Buttons + Arrow Keys).
- [x] Implement Drag-and-Drop upload overlay.
- [x] Fix Face Detection box alignment and hover visibility.
- [x] Fix blue tint on generated face thumbnails.
- [x] Overhaul Database Schema to support Bounding Boxes and Timestamping.
- [x] Fix GPS coordinate extraction (float/fraction handling) and Map visualization.
- [x] Fix Real-Time WebSocket updates for new media.
- [x] Implement AI Training / Face Correction (Evolution Map / Active Learning).
- [x] Implement "Manual Entity Adding" (Draw boxes for missed faces/pets).
- [x] Upgrade Attribute Classification (CLIP) with "Google Photos-style" massive vocabulary.
- [x] Optimize CLIP model (Patch16) and thresholding logic for better accuracy.
- [x] Fix EXIF Date handling (prioritize DateTimeOriginal over filesystem dates).
- [x] Replace CLIP and YOLO12s with YOLO8s-World for unified object and attribute detection.
- [x] Implement Multi-Pass AI Pipeline:
    - [x] **Pass 1 (Global):** Region-based (128x128) color classification & image quality analysis (Blur, Brightness, Contrast).
    - [x] **Pass 2 (YOLO):** High-sensitivity (conf=0.1) object & scene detection with custom vocabulary.
    - [x] **Pass 3 (OCR):** Always-on text extraction for improved searchability.
- [x] Clean up analysis UI by merging "Attributes" descriptors directly into searchable tags.
- [x] Consolidate utility modules: Removed legacy `attribute_classifier` and `color_classifier` in favor of `global_features`.

