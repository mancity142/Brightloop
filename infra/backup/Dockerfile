# Backup/off-site image: Postgres client tools plus the AWS CLI and openssl.
#
# The stock postgres:16-alpine image has pg_dump/pg_restore but neither the
# AWS CLI nor the openssl binary, both required for encrypted S3 off-site
# copies (infra/backup/offsite_s3.sh). Keeping the base image means the
# pg_dump/pg_restore versions stay matched to the server image.
FROM postgres:19-alpine

RUN apk add --no-cache aws-cli openssl

# Scripts are bind-mounted read-only at /scripts by compose; the entrypoint
# is selected per service there.
