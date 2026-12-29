# genieacs-sim 0.9.0 (MIT). Its native XML library builds only on an old Node.
FROM node:10-buster
RUN npm install -g --unsafe-perm genieacs-sim@0.9.0
COPY sim-patch.js /tmp/sim-patch.js
RUN node /tmp/sim-patch.js "$(npm root -g)/genieacs-sim"
USER node
