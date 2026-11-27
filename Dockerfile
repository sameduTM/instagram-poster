FROM python:3.14-alpine

WORKDIR /app

COPY requirements.txt .

EXPOSE 5050

RUN pip install -r requirements.txt

COPY . .

CMD [ "python3", "app.py" ]