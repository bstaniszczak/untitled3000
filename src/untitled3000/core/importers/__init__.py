"""Import from Sublime Text: settings, key bindings and colour schemes (pure logic, no wx).

* :mod:`.resources` — finding Sublime's folders, indexing loose files and
  ``.sublime-package`` zips, Sublime's JSON dialect;
* :mod:`.settings_import` — preferences mapping table;
* :mod:`.keymap_import` — keys, ``context`` → ``when``, command mapping table;
* :mod:`.colors`, :mod:`.selector`, :mod:`.color_scheme` — colour values, scope selectors,
  scheme → theme conversion;
* :mod:`.plan` — the preview (what is written where, what is skipped and why) and applying
  it with backups.
"""
