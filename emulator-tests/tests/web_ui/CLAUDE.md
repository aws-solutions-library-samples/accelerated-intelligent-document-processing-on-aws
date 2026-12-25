# web_ui

Tests here assert what a user sees and does in the browser.

**Belongs here:** a path through several screens whose result depends on the backend, such
as an upload whose results appear.

**Goes elsewhere:** one component's behaviour, which the UI's own tests check
(`make ui-test`). Whether a screen is easy to use is the
[UX test](../../../.claude/skills/ux-test/SKILL.md).

Find elements by their role and their text, as a user does. Import Playwright inside the
test, because the file is also read where no browser is installed. These tests need Node 26
and the browser `emulator-setup` installs. Without them they are reported as not run.

The test process makes the page's calls for it (`harness/browser.py`). The emulator refuses
a call that names another site's origin, and refuses the signed upload form. So a test here
does not prove the buckets' cross-origin rules, or the limits in the signed form.
