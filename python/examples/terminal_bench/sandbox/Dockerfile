ARG TASK_IMAGE
FROM node:22-alpine AS claude
RUN npm pack --ignore-scripts --pack-destination /tmp @anthropic-ai/claude-code-linux-x64@2.1.301 \
    && tar -xzf /tmp/anthropic-ai-claude-code-linux-x64-2.1.301.tgz -C /tmp package/claude

FROM ${TASK_IMAGE}
COPY --from=claude /tmp/package/claude /usr/local/bin/agent-kit-claude
