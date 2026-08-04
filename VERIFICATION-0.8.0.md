# ScreenLingo 0.8.0 Verification

## Frozen Artifacts

- Baseline: `ScreenLingo-0.7.2.zip`
- Baseline SHA-256: `BC543D35D86260B4E70D48166D77AC458D92BA2B5D014C53B1D4F578C4A3E509`
- Modified: `ScreenLingo-0.8.0.zip`
- Modified SHA-256: `1B4A7528483C0C3DCEEE013A213B4649456E6CB07294FBB3CE2F1678AE53D98D`
- Patch: `ScreenLingo-0.8.0.patch`
- Patch SHA-256: `8FFC4F3B26EEBA7C6E4B60626FAC0A9E03CDF790E036A9AD09B33B61CBC673E2`
- Rollback: `rollback-0.8.0.ps1`
- Rollback SHA-256: `D531B8646B4F4F388844D0C0156E66BD27495BC9764A8067C70803208AEA6E19`

The ZIP contains 12 required files and excludes `__pycache__`, `.pyc`, user configuration, and API credentials.

## Changed Behavior

- Configuration schema 8 migrates visual-novel use to bottom subtitles, automatic control-panel minimization, quality mode, a 0.8-second local frame check, and a bounded change threshold.
- Frame change detection combines the global mean with localized high-contrast changes, so small dialogue replacements are detected without accumulated animated-background noise.
- Frames skipped by the threshold become the next comparison baseline, preventing animation from accumulating into redundant API requests.
- Existing subtitles remain visible while a request runs. An intersecting overlay is hidden only during capture and restored immediately afterward.
- Visual-novel responses distinguish active bright dialogue from faded history. Only the active current line is displayed; menus retain all active choices.
- Starting real-time mode with an existing subtitle no longer forces a duplicate request for the same page.
- Cost saving remains based on change detection, caching, image limits, and response limits; it no longer slows local frame checks to 2.5 seconds.
- Global controls changed from bare F8/F9/F10 to Ctrl+Shift+F8/F9/F10 to reduce conflicts with game auto-play and fast-forward controls.
- The built-in translation skill explicitly preserves register, terminology, facts, tone, and current visual-novel context while omitting faded history.

## Baseline Verification

Input: fresh extraction of `ScreenLingo-0.7.2.zip`.

```powershell
python -m unittest discover -s tests -v
```

Literal result: `Ran 28 tests in 0.040s`, `OK`, `BASELINE_TEST_EXIT=0`.

## Modified Verification

Input: fresh extraction of `ScreenLingo-0.8.0.zip`.

```powershell
python -m unittest discover -s tests -v
python -m compileall -q screenlingo tests
```

Literal results: `Ran 36 tests in 0.039s`, `OK`, `PACKAGE_TEST_EXIT=0`, `PACKAGE_COMPILE_EXIT=0`.

Covered regressions include localized dialogue detection, animated outlier rejection, current-line parsing, context-only previous translations, subtitle persistence and scrolling, duplicate-start suppression, cache bounds, API error pausing, model validation, DPAPI round trips, and translation-skill profiles.

## Patch Verification

Input: fresh extraction of `ScreenLingo-0.7.2.zip`.

```powershell
git -c core.autocrlf=false apply --check ScreenLingo-0.8.0.patch
git -c core.autocrlf=false apply ScreenLingo-0.8.0.patch
```

Literal results: `PATCH_APPLY_CHECK_EXIT=0`, `PATCH_APPLY_EXIT=0`, `PATCH_MATCH_DIFFS=0`.

After applying the patch, all 12 file paths and SHA-256 values exactly match the frozen 0.8.0 package staging tree.

## Credential Verification

```powershell
rg -n 'sk-[A-Za-z0-9_-]{16,}' <fresh-0.8.0-extraction>
```

Literal result: `SECRET_MATCHES=0`.

The user's saved API key remains only in the external Windows DPAPI-protected `%APPDATA%` configuration and is not included in any release artifact.

## Rollback Verification

Input directory contained `ScreenLingo-0.8.0.zip` extracted as `ScreenLingo`, `ScreenLingo-0.7.2.zip`, and `rollback-0.8.0.ps1`.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\rollback-0.8.0.ps1
```

Literal results: `Rollback complete. Current package restored from ScreenLingo-0.7.2.zip.`, `ROLLBACK_EXIT=0`, restored `__version__ = "0.7.2"`, `ROLLBACK_BACKUPS=1`.

## Manual Test Status

- Real Steam visual-novel testing confirmed automatic panel minimization, a non-overlapping bottom subtitle, quality-mode translation, and filtering of faded dialogue history during development.
- A bare F8 had enabled the game's own auto-play during testing. After the final hotkey change, bare F8 was used to stop auto-play and the same page remained stable across two captures five seconds apart.
- Ctrl+Shift+F9 triggered ScreenLingo and minimized its panel. The final screenshot command was interrupted with Codex covering the game, so that image is not counted as final visual acceptance evidence.

This is a frozen partial-acceptance build. No further optimization is included after this record.
