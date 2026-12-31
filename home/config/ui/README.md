# ~/.config/ui — the desktop's UI library

Tokens (moved to `~/src/design-system/tokens.toml`), templates (`templates/`), the generator (`build.py`, aka `ui-build`),
components (`components/`), apps (`apps/`). Generated output goes to `build/` (git-ignored) and
into each app's config.

**Documentation lives in one place:** `~/system/docs/ui-library.md` (this folder is
`~/system/home/config/ui`). Edit tokens → run `ui-build`. Switch theme → `ui-theme <name>` (active theme: `theme`).
