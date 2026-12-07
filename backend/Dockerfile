FROM python:3.12-slim

# Non-root user per SPEC §14 ("containers run as non-root").
RUN groupadd --gid 1000 app && useradd --uid 1000 --gid app --shell /bin/bash --create-home app

# tesseract-ocr: system binary pytesseract wraps (not a pip package). Used as the
# Tier-2 OCR fallback when RapidOCR's confidence is low (SPEC §4).
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# RapidOCR downloads its ONNX models on first use. Warm it up now against a
# throwaway generated image so the models are baked into this layer instead
# of being fetched (and requiring network access) on first real request.
RUN python -c "\
from PIL import Image, ImageDraw; \
from rapidocr import RapidOCR; \
img = Image.new('RGB', (300, 80), color='white'); \
draw = ImageDraw.Draw(img); \
draw.text((10, 25), 'WARMUP TEXT 123', fill='black'); \
img.save('/tmp/warmup.png'); \
RapidOCR()('/tmp/warmup.png')"

# fastembed downloads BAAI/bge-small-en-v1.5's ONNX weights on first use.
# Warm it up now so the model is baked into this layer instead of being
# fetched (and requiring network access) on first real request -- same
# reasoning and shape as the RapidOCR warmup above.
RUN python -c "\
from fastembed import TextEmbedding; \
list(TextEmbedding('BAAI/bge-small-en-v1.5').embed(['warmup text']))"

COPY . .

RUN mkdir -p /data && chown -R app:app /app /data

USER app

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
