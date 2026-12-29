# An invented app for the deploy engine's tests. Made-up data only.
FROM python:3.12-alpine
RUN apk add --no-cache postgresql-client
ARG VERSION
ARG REVISION
COPY app.py check.py migrate.py /app/
COPY deploy/${VERSION}/ /dotmac/deploy/
ENV APP_VERSION=${VERSION}
LABEL org.opencontainers.image.revision=${REVISION}
CMD ["python", "/app/app.py", "web"]
