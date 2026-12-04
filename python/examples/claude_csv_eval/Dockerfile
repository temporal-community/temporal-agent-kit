FROM python:3.13-slim

RUN pip install --no-cache-dir --no-deps claude-agent-sdk==0.2.168 \
    && ln -s "$(python -c 'import sysconfig; print(sysconfig.get_path("purelib"))')/claude_agent_sdk/_bundled/claude" /usr/local/bin/claude \
    && claude --version

WORKDIR /workspace
