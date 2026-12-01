# C and C++

C and C++ files (`.c`, `.cpp`, `.cc`, `.cxx`, `.h`, `.hpp`, `.ino` …) get:

- **code intelligence** from **clangd** (LLVM's language server): problems as you type,
  completion, hover, go to definition / declaration, references, rename, formatting
  (clang-format), quick fixes, the Outline pane and `@` / `#` symbols — everything described
  in [Code intelligence](language-servers.md);
- **Switch Header / Source** — **Alt+O** (*Code* menu);
- **debugging** with **lldb-dap** (LLVM's debugger) through the usual debugger UI
  ([Debugging](debugging.md)): breakpoints (conditions, hit counts, logpoints), stepping,
  variables, watches, the Debug Console, attaching to a running program; **gdb** (14 or
  newer) can be used instead.

Nothing is installed for you. Install **LLVM** (the official Windows installer puts
`clangd.exe`, `clang-format.exe` and `lldb-dap.exe` into `C:\Program Files\LLVM\bin`; the
editor looks there even when it is not on `PATH`; macOS: Homebrew `llvm` or Xcode; Linux:
the `clangd` / `lldb` packages).

## Quick start with CMake

1. Let CMake write the compilation database — clangd needs it to know your include folders,
   defines and language standard:

   ```
   cmake -S . -B build -G Ninja -DCMAKE_EXPORT_COMPILE_COMMANDS=ON -DCMAKE_BUILD_TYPE=Debug
   cmake --build build
   ```

   (or put `set(CMAKE_EXPORT_COMPILE_COMMANDS ON)` into `CMakeLists.txt`). With the Visual
   Studio generator there is no `compile_commands.json`: use Ninja (or "NMake Makefiles"
   from a *Developer Command Prompt*).
2. Open the project folder and a `.cpp` file. The status bar shows clangd starting; after a
   moment problems are underlined and completion works. clangd indexes the whole project in
   the background (go to definition / references also find files that are not open); the
   index is kept in `.cache/clangd/` in the project — add `.cache/` to `.gitignore`.
3. Click the margin left of a line number (or **F9**) to set a breakpoint, press **F5** and
   pick **C++: Launch program (lldb-dap)**; it asks for the program to debug (the newest
   program under `build/` is suggested). **Debug → Open launch.json** creates a
   `.untitled/launch.json` with C++ configurations to edit instead.

## Where clangd finds `compile_commands.json`

clangd itself looks next to each file, in its parent folders and in their `build/`
subfolder. The editor additionally finds the newest one in `build/<anything>/`,
`out/build/<preset>/` (Visual Studio's CMake presets), `cmake-build-*/` (CLion),
`builddir/` (Meson) and passes it with `--compile-commands-dir`. To pick one yourself, set
`lsp.clangd.compile_commands_dir` (relative to the project), best per project in
`.untitled/project.json`:

```jsonc
{"settings": {"lsp.clangd.compile_commands_dir": "build/debug"}}
```

Files that are not in the database (a new file before CMake runs again, a single test file)
are compiled with `lsp.clangd.fallback_flags`, e.g. `["-std=c++20", "-Iinclude"]`. A
`compile_flags.txt` (one flag per line) in the project works too. Per-folder clangd options
(extra flags, removed flags, diagnostics) go into a `.clangd` file — see
[clangd's configuration](https://clangd.llvm.org/config).

## ESP32 / cross compilers (ESP-IDF, ARM)

`idf.py build` writes `build/compile_commands.json` (clangd finds it). The compiler in it is
`xtensa-esp32-elf-gcc`, which clangd does not run unless you allow it — then it asks that
compiler for its system include folders:

```jsonc
// .untitled/project.json of the ESP-IDF project
{"settings": {"lsp.clangd.query_driver": ["**/xtensa-esp32*-elf-*", "**/riscv32-esp-elf-*"]}}
```

GCC-only flags that clang does not know (`-mlongcalls`, `-fstrict-volatile-bitfields` …)
become errors; remove them in a `.clangd` file in the project root:

```yaml
CompileFlags:
  Remove: [-mlongcalls, -fstrict-volatile-bitfields, -fno-tree-switch-conversion, -mtext-section-literals]
```

(Espressif also ships its own clangd build with `idf.py -B build-clang -D IDF_TOOLCHAIN=clang
reconfigure`; point `lsp.clangd.path` at it if you use that.)

## clangd settings

All in `lsp.clangd` (see the [settings reference](reference/settings.md)):

| Setting | Default | |
|---|---|---|
| `path` | `""` | clangd executable (e.g. a newer one, or Espressif's) |
| `compile_commands_dir` | `""` | folder with `compile_commands.json` (see above) |
| `query_driver` | `[]` | compilers clangd may run (cross compilers) |
| `background_index` | `true` | index the whole project |
| `header_insertion` | `"never"` | `"iwyu"`: completing a symbol also adds its `#include` |
| `clang_tidy` | `false` | also show clang-tidy warnings (configured in `.clang-tidy`) |
| `fallback_flags` | `[]` | flags for files outside the database |
| `args` | `[]` | more clangd arguments, e.g. `["--log=verbose"]` |

They change clangd's command line, so clangd restarts when you change one. The server entry
itself is `lsp.servers.clangd` (turn it off with `"enabled": false`). Formatting uses the
project's `.clang-format` file (LLVM style without one).

## Switch Header / Source (Alt+O)

Opens `geometry.h` from `geometry.cpp` and back. clangd answers first (it knows which header
declares what the source defines); without clangd the editor looks for a file of the same
name next to it, then in the paired folder (`include/` ↔ `src/`).

## Debugging

Launch configurations in `.untitled/launch.json` with `"type": "lldb-dap"`:

```jsonc
{
  "configurations": [
    {
      "name": "C++: Launch program (lldb-dap)",
      "type": "lldb-dap",
      "request": "launch",
      "program": "${workspaceFolder}/build/hello.exe", // ".exe" may be left out on Windows
      "args": ["--verbose"],
      "cwd": "${workspaceFolder}",
      "env": {"MY_VAR": "1", "REMOVE_ME": null},
      "build": "cmake --build build", // run first; a failed build stops here
      // "stopOnEntry": true,
      // "initCommands": ["settings set target.max-children-count 512"], // lldb commands
    },
    {
      "name": "C++: Attach to process (lldb-dap)",
      "type": "lldb-dap",
      "request": "attach",
      "pid": "${input:pid}", // asked when it starts
    },
  ],
  "inputs": [{"id": "pid", "description": "Process id to attach to"}],
}
```

- **`build`**: a command line (run by the shell, `cmd.exe` on Windows) or a list
  `["ninja", "-C", "build"]`. It runs before every start of that configuration in its `cwd`,
  its output appears in the Debug Console, and the debugger only starts when it succeeds.
  **Shift+F5** while it builds stops the build. In a command line, the value of a variable
  such as `${file}` is quoted for the shell, so a file named `a & b.c` stays one argument
  (`"cc ${file}"` and `"cc \"${file}\""` both work); a value cmd.exe cannot carry (one
  with a double quote) stops the start with a message — use the list form for it.
- **Compile with debug information and without optimisation**: `-g -O0` (CMake
  `-DCMAKE_BUILD_TYPE=Debug`), MSVC `/Zi /Od`. On Windows both PDB (the default of MSVC,
  clang-cl and clang) and DWARF (`clang++ -g -gdwarf -fuse-ld=lld`) work; prefer PDB — the C
  runtime's own frames are named in the Call Stack only with PDB.
- **Debug Console**: expressions are evaluated by lldb (`total + p.x`, `label`); an lldb
  command needs a backtick first: `` `bt ``, `` `frame variable -R v ``,
  `` `parray 3 v._Mypair._Myval2._Myfirst ``.
- **Exception breakpoints** (Breakpoints pane): *C++ Throw* / *C++ Catch*.
- Any other lldb-dap option (`initCommands`, `preRunCommands`, `sourceMap`, `waitFor` …)
  can be added to the configuration; it is passed on unchanged.

### lldb-dap on Windows needs Python 3.10

LLVM's Windows lldb is linked against **`python310.dll`** (LLVM 21): without it lldb-dap does
not start. The editor looks on `PATH`, in the python.org install folders
(`%LOCALAPPDATA%\Programs\Python\Python310`, `C:\Program Files\Python310`) and in uv / pyenv-win
managed Pythons, and adds the folder it finds for the debugger only. If there is none, the
Debug Console says so: install **Python 3.10 (64-bit)** from python.org, or set
`debug.lldb_python_dir` to a folder that contains `python310.dll`. Nothing else uses it.

### Known limits (lldb with the MSVC standard library)

Programs built for Windows (MSVC, clang-cl, or clang's default MSVC target) use Microsoft's
standard library: `std::string` is shown as text, but **`std::vector` / `std::map` show
`size=0` and no elements** (lldb 21 has no formatter for them), and calling member
functions such as `v.size()` in the console fails. Look at the raw members instead
(`v._Mypair._Myval2._Myfirst[1]`, or `` `parray 3 v._Mypair._Myval2._Myfirst ``).
`pts[1]` on a vector fails with "ambiguous operator" for the same reason.

### gdb

`"type": "gdb"` uses GDB's own debug adapter (`gdb --interpreter=dap`, **GDB 14 or newer**,
built with Python), found via `debug.gdb_path`, `"debuggerPath"` in the configuration or
`gdb` on `PATH`. The same keys work (`program`, `args`, `cwd`, `env`, `stopOnEntry`,
`pid`); for a remote target (gdbserver, OpenOCD) use `"request": "attach"` with
`"target"`:

```jsonc
{
  "name": "ESP32: attach over OpenOCD (gdb)",
  "type": "gdb",
  "request": "attach",
  "debuggerPath": "xtensa-esp32-elf-gdb", // the ESP-IDF tools' gdb
  "program": "${workspaceFolder}/build/app.elf",
  "target": "localhost:3333", // "target remote" after OpenOCD is running
}
```

The gdb adapter has not been tried with a real gdb yet (there is none on the development
machine); treat it as experimental. On Windows lldb-dap is the tested one.
