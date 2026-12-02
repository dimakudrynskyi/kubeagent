FROM node:22-alpine AS dev
WORKDIR /ui
COPY package.json package-lock.json ./
RUN npm ci
COPY . .
EXPOSE 5173
CMD ["npm", "run", "dev", "--", "--host"]

FROM dev AS build
RUN npm run build

FROM nginx:1.27-alpine AS serve
COPY --from=build /ui/dist /usr/share/nginx/html
EXPOSE 80
