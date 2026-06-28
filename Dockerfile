FROM python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Allow TLS 1.0 and weak ciphers for Samsung appliances
RUN echo "[openssl_init]\nssl_conf = ssl_sect\n\n[ssl_sect]\nsystem_default = system_default_sect\n\n[system_default_sect]\nMinProtocol = TLSv1\nCipherString = DEFAULT:@SECLEVEL=0" >> /etc/ssl/openssl.cnf

COPY main.py .

CMD ["python", "main.py"]
