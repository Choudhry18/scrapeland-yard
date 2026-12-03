"""The entry point for a Hugging Face Gradio Space. The Space runs this file with Python and serves port 7860."""

import os

import uvicorn

uvicorn.run("scrapeland_yard.app:app", host="0.0.0.0", port=int(os.environ.get("GRADIO_SERVER_PORT", 7860)))
