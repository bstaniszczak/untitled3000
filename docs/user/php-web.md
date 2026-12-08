# PHP, Symfony and web projects

Untitled 3000 colours and understands the files of a PHP / Symfony or Node project: PHP,
Twig, JavaScript, TypeScript, CSS, SCSS, Less, HTML, JSON, YAML, XML and `.env` files. Code
intelligence (completion, problems, hover, go to definition, references, rename,
formatting) comes from language servers you install once; see
[Code intelligence](language-servers.md) for what they do in the editor.

## Files and colours

| Syntax | Files |
|---|---|
| PHP | `*.php`, `*.phtml`, `*.phpt` — HTML outside `<?php … ?>`, PHP inside |
| Twig | `*.twig`, `*.html.twig` — HTML with `{{ … }}`, `{% … %}` and `{# … #}` |
| JavaScript | `*.js`, `*.mjs`, `*.cjs`, `*.jsx` |
| TypeScript | `*.ts`, `*.mts`, `*.cts`, `*.tsx` |
| CSS / SCSS / Less | `*.css` / `*.scss` / `*.less` (SCSS and Less: variables, nesting, `//` comments) |
| Dotenv | `.env`, `.env.local`, `.env.test`, `.env.dist` …, `*.env` |
| JSON | also `composer.lock`, `symfony.lock`, `.prettierrc`, `.eslintrc`, `*.json5` |
| YAML | also `phpstan.neon` (NEON) |
| XML | also `phpunit.xml.dist`, `*.xlf` / `*.xliff` (translations) |

*Toggle Comment* uses `//` in PHP, JavaScript, TypeScript, SCSS and Less, `{# … #}` in Twig
and `#` in `.env` files. Another file name can be mapped with `files.associations`, e.g.
`{"*.tpl": "twig"}`.

## Language servers

| Language | Server (`lsp.servers.<name>`) | Install |
|---|---|---|
| PHP | `intelephense` | `npm install -g intelephense` |
| PHP (alternative, off) | `phpactor` | `composer global require phpactor/phpactor` |
| Twig | `twiggy` | `npm install -g twiggy-language-server` |
| JavaScript, TypeScript | `typescript` (TypeScript 7's `tsc --lsp`) | `npm install --save-dev typescript` in the project |
| JavaScript, TypeScript on TypeScript ≤ 6 (off) | `typescript-language-server` | `npm install -g typescript-language-server typescript@6` |
| CSS, SCSS, Less | `css` | `npm install -g vscode-langservers-extracted` |
| HTML | `html` | `npm install -g vscode-langservers-extracted` |
| JSON (off) | `json` | `npm install -g vscode-langservers-extracted` |

All but phpactor run on [Node.js](https://nodejs.org), which must be installed. A server
starts with the first file of its language; until it is installed the status bar says
`… not installed` and *Language Servers…* shows the command to run.

**Where the servers are looked for.** In a [trusted folder](settings.md#trusted-folders)
the project's own copies come first: `node_modules/.bin` (installed with `npm install
--save-dev …`) and `vendor/bin` (`composer require --dev …`), after the project's `.venv`.
Then `PATH`, plus the usual tool folders of an app started from the Dock or a desktop
launcher (`~/.local/bin`, Homebrew, `/usr/local/bin`). A Node installed with nvm is only on
your terminal's `PATH`: start the editor from that terminal (`u3k .`) or set
`lsp.servers.<name>.command` to the full path.

### PHP: intelephense or phpactor

[Intelephense](https://intelephense.com) is on by default: it indexes the project and its
`vendor/` folder and knows the PHP standard library. Its free version covers completion,
problems, hover, go to definition, references and formatting; rename, go to implementation
and some others need a licence key (`"initialization_options": {"licenceKey": "…"}`).
Its settings go under `lsp.servers.intelephense.settings.intelephense`, e.g. the PHP
version of the project:

```jsonc
// .untitled/project.json
{
  "settings": {
    "lsp": {
      "servers": {
        "intelephense": {
          "settings": {"intelephense": {"environment": {"phpVersion": "8.3.0"}}}
        }
      }
    }
  }
}
```

[Phpactor](https://phpactor.readthedocs.io) is free and open source, and also renames. To
use it instead, turn one off and the other on:

```jsonc
"lsp": {
  "servers": {
    "intelephense": {"enabled": false},
    "phpactor": {"enabled": true}
  }
}
```

Phpactor loads the project's Composer autoloader, so it runs code of the project: it is
started only in a [trusted folder](settings.md#trusted-folders) (`"trusted_only": true`;
elsewhere the status message says why it did not start).

### Twig

[Twiggy](https://github.com/moetelo/twiggy) completes variables, filters, functions,
template names and Symfony route names, goes to the definition of templates (`{% extends
'base.html.twig' %}`, `include`, `embed`) and blocks, and shows hover help. To learn a Symfony
app's routes, functions and globals it runs `php bin/console` — only in a trusted folder; in
another folder `twiggy.framework` is set to `"ignore"` and it works from the templates
alone. Settings: `lsp.servers.twiggy.settings.twiggy` (`framework`, `phpExecutable`,
`symfonyConsolePath`).

### JavaScript and TypeScript

The `typescript` server is TypeScript 7's own language server (`tsc --lsp --stdio`), for
`.js` and `.ts` files alike; `tsconfig.json` / `jsconfig.json` decide the rest. It reports
problems only when asked, so the editor asks after each pause in typing
(`"pull_diagnostics": true`). The project's `node_modules/.bin/tsc` comes first, so each
project uses its own TypeScript version.

A project still on **TypeScript 6 or older** (whose `tsc` has no `--lsp`; the status bar then
says `typescript crashed`) uses `typescript-language-server` instead. It runs the project's
own tsserver, so like phpactor it starts only in a trusted folder:

```jsonc
"lsp": {
  "servers": {
    "typescript": {"enabled": false},
    "typescript-language-server": {"enabled": true}
  }
}
```

### CSS, SCSS, Less, HTML and JSON

The `css`, `html` and `json` servers come from the `vscode-langservers-extracted` package.
`css` handles CSS, SCSS and Less (property and value completion, colours, unknown
properties, go to the definition of variables and mixins, formatting); `html` completes tags
and attributes and the CSS / JavaScript inside a page. The `json` server is off by default
(the editor checks its own settings files); turned on, it checks `composer.json`,
`package.json`, `tsconfig.json` … against their schemas, which it downloads.
