# Contributing to Terminal Genius

Thanks for helping make local AI command execution easier to review.

## First contributions

- Try the harmless demo on macOS, Windows or Linux and share the OS, Python version and AI client version.
- Improve client-specific setup documentation using a real local test.
- Add regression tests for command validation, approval, cancellation or protocol compatibility.
- Improve accessible keyboard navigation in the approval page.

## Development

Use Python 3.11 or later. Fork the repository and create a focused branch.

```sh
python3 -m unittest discover -s tests -v
python3 terminal_genius.py --version
```

Describe what changed and how you tested it in your pull request. Include expected and actual behavior for bug reports. Remove secrets, command output containing private data, and local approval URLs before posting.

## Security boundaries

No unattended approval, public command endpoint, or implicit shell execution. Do not present workspace path checks as filesystem sandboxing. Any proposed remote access feature needs a separate threat model and review.

Report security issues using [SECURITY.md](SECURITY.md), rather than posting public exploitation details.

All contributions are under the project's MIT licence.
