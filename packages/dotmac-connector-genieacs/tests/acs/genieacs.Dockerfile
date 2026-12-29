FROM node:20-bookworm-slim
RUN npm install -g genieacs@1.2.13
USER node
