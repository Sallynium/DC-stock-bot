# StockMaster Bot — Railway Docker 常駐部署 (背景 worker，無需對外開 port)
FROM python:3.12-slim

# 時區為金融交易強依賴 (可由環境變數 TZ 覆寫)
ENV TZ=Asia/Taipei \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

CMD ["python", "bot.py"]
