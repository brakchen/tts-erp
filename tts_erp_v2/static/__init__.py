"""tts_erp_v2.static — design-token CSS + page JS for the operator console.

Mounted by ``tts_erp_v2.app:build_app()`` via ``StaticFiles(directory=...)``
under the ``/static/`` URL prefix.

Only files in this directory are served — sub-package layout matches the
URL path: ``/static/vendor/bootstrap.min.css`` → ``tts_erp_v2/static/vendor/bootstrap.min.css``,
``/static/js/console.js`` → ``tts_erp_v2/static/js/console.js``，``/static/js/console-render.js`` → ``tts_erp_v2/static/js/console-render.js``（console.js 拆分出的伴随文件，两者共用 window.TTSConsole 命名空间）。

No Python module of substance lives here; the directory exists so the
``StaticFiles`` mount has a stable target during tests.
"""
