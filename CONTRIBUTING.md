# Contributing

Open an issue before a large change. To run the tests:

```bash
pip install aiohttp
python run_tests.py
node --check ui/dist/index.mjs
```

`ui/dist/index.mjs` is plain ES module source. There is no build step.
Use fictional names and `.example` addresses in tests and docs.
