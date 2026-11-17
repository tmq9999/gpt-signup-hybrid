
# syntax=docker/dockerfile:1

FROM python:3.12-bookworm

ENV PYTHONDONTWRITEBYTECODE=1
ENV PYTHONUNBUFFERED=1
ENV PYTHONPATH=/opt

WORKDIR /opt/gpt_signup_hybrid

# Install Python dependencies
COPY requirements.txt ./
RUN python -m pip install --no-cache-dir -r requirements.txt

# Copy application source
COPY . .

# Install Multilogin SDK
RUN python -m pip install --no-cache-dir ./MultiloginSDK

# Install Gmail94 SDK from prebuilt wheel
COPY --from=gmail94 /dist/gmail94-0.1.0-py3-none-any.whl /tmp/

RUN pip install --no-cache-dir \
    /tmp/gmail94-0.1.0-py3-none-any.whl

# Install Firefox and system dependencies
RUN python -m playwright install --with-deps firefox

# Download Camoufox browser
RUN python -m camoufox fetch

# Create runtime directories
RUN mkdir -p runtime/profiles/template \
    runtime/profiles/camoufox_template \
    runtime/sessions \
    runtime/outlook_state \
    runtime/outlook_pool \
    runtime/har_hybrid

EXPOSE 8083

CMD ["python", "-m", "gpt_signup_hybrid", "web", "--host", "0.0.0.0", "--port", "8083"]
