FROM python:3.12-alpine

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PRINT_CONCIERGE_STATE_DB=/data/state.sqlite3 \
    PRINT_CONCIERGE_AUDIT_LOG=/data/audit.jsonl

RUN addgroup -g 1000 -S concierge \
 && adduser -u 1000 -S -G concierge -h /data concierge \
 && mkdir -p /data \
 && chown concierge:concierge /data

COPY src/print_concierge /usr/local/lib/python3.12/site-packages/print_concierge

RUN printf '#!/usr/bin/env python3\nimport sys\nfrom print_concierge.interfaces.cli import main\nraise SystemExit(main(sys.argv[1:]))\n' > /usr/local/bin/print-concierge \
 && printf '#!/usr/bin/env python3\nfrom print_concierge.interfaces.mcp_server import main\nraise SystemExit(main())\n' > /usr/local/bin/print-concierge-mcp \
 && chmod 0755 /usr/local/bin/print-concierge /usr/local/bin/print-concierge-mcp

USER concierge
WORKDIR /data

ENTRYPOINT ["print-concierge"]
CMD ["--help"]
