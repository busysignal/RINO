# Style of the code

What the code of RINO looks like, and how it is commented. It follows the usual standard of each language, so that people who know the language feel at home. Where RINO differs, the last section says so. GitHub checks most of this for every change: see `.github/workflows/ci.yml`.

| Language | Standard | Formatted with | Checked with |
|---|---|---|---|
| Python | [PEP 8](https://peps.python.org/pep-0008/), descriptions by [PEP 257](https://peps.python.org/pep-0257/) in [Google's form](https://google.github.io/styleguide/pyguide.html#38-comments-and-docstrings) | `ruff format` | `ruff check` |
| Shell | [Google Shell Style Guide](https://google.github.io/styleguide/shellguide.html) | `shfmt -i 4 -bn -ci` | `shellcheck` |
| JavaScript | [JSDoc](https://jsdoc.app/) descriptions | `prettier` | `node --check` |
| CSS | One property for each line | `prettier` | |

## Comments: three levels

1. **Every file** begins with what it is for, and with what one must know before changing it.
2. **Every function and class** has a description: one line that says what it does, then its arguments, what it returns, and which errors it raises. A function whose first line says it all, such as "Closes the IQ file safely", needs no more.
3. **Every step inside a longer function** has a comment above it. It says what the step achieves, or why it is needed. It does not repeat the code.

Longer files are divided into sections: `# ---- what follows ----`, and in the installers by numbered headings. Parts that came with a version carry its number, such as `# 2.1:`.

## Python

```python
def _numbers(text, what):
    """Reads numbers that are separated by commas or spaces.

    Args:
        text: The text to read.
        what: Name of the setting, for the message.

    Returns:
        A list of floats.

    Raises:
        ConfigError: If one of them is not a number.
    """
```

- Descriptions say what the function does: "Reads", not "Read".
- Lines of at most 99 characters. Only texts for people, SQL and HTML may go up to 120.
- `ruff check` refuses a function or class without a description.

## Shell

```bash
# Puts another version in place. The program only: new data stays.
# Globals: RELEASES
# Arguments: last or before
# Returns: 1 if there is none
go_back() {
```

- `set -euo pipefail` in every script, quotes around every variable.
- What is downloaded and run at once (`curl ... | sudo bash`) is one function, called on the last line. Half a download then does nothing.

## JavaScript

```js
/**
 * Says how a site is doing.
 *
 * @param {string} id Site ID.
 * @returns {string} "live" while it receives, "idle", or "off".
 */
function siteState(id) {
```

- No framework and no build step: the server sends the files as they are.
- Text from outside goes through `el()`, which never reads it as HTML.

## Before a change is uploaded

```
pip install ruff==0.16.9 shfmt-py==3.7.0.1
ruff format . && ruff check .
shfmt -i 4 -bn -ci -w *.sh server/install.sh receiver/install.sh demo/run-demo.sh tools/github.sh
npx prettier@3.10.3 --write "server/rino_server/static/*.js" server/rino_server/static/style.css
```

## Where RINO differs, and why

- **Python lines may have 99 characters** instead of 79. PEP 8 allows that for a team that agrees on it. Comments and descriptions use the same limit instead of 72.
- **Shell is indented by 4 spaces** instead of 2, and long messages and commands stay on one line, so that people can search for them.
- **`server/install.sh` and `receiver/install.sh` have no `main` function.** They run once from top to bottom, and their numbered headings show the order.
- **Tests need no descriptions.** Their names say what they prove.
- **`leaflet/` and `qrcode/`** are the work of others, and stay as they are.
