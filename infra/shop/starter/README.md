# Shop Demo

Starter service of the SHOP project. `python app.py` serves on :8080; `GET /health` returns `{"env", "version"}`.
Tests: `python -m pytest -q`. Every push is tested by Jenkins (`shop-mr-ci`, status on the commit); every merge to
`main` is built and deployed by `shop-ci`.
