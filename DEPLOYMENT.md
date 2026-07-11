# 部署指南 · Contract Analyzer

本项目由两部分组成：

- React/Vite 前端
- FastAPI 后端，负责上传合同、调用 DeepSeek、保存任务、生成报告

GitHub Pages 只能托管前端静态文件，不能单独运行完整系统。推荐使用 Render 部署一个 Docker Web Service：Docker 镜像会先构建前端，再把前端静态文件复制到后端，由 FastAPI 同时提供页面和 API。

## 方案 A：Render Blueprint

适合快速上线给少量用户试用。

### 1. 上传到 GitHub

在项目根目录执行：

```powershell
git init
git add .
git commit -m "initial contract analyzer"
git branch -M main
git remote add origin https://github.com/你的用户名/你的仓库名.git
git push -u origin main
```

确认不要提交 `.env`。本项目 `.gitignore` 已经忽略 `.env`、`data/`、`node_modules/`、`frontend/dist/`。

### 2. Render 创建 Blueprint

1. 打开 Render
2. 点击 `New +`
3. 选择 `Blueprint`
4. 连接你的 GitHub 仓库
5. Render 会自动读取根目录的 `render.yaml`
6. 创建名为 `contract-analyzer` 的 Web Service

### 3. 设置环境变量

Render 会提示你填写 `sync: false` 的变量。

必须填写：

```text
DEEPSEEK_API_KEY=你的 DeepSeek Key
```

可选：

```text
AUTH_TOKEN=
```

`AUTH_TOKEN` 留空表示开放访问；填任意非空值后，所有 `/api/tasks/*` 请求都必须携带 `X-Auth-Token` 头（SSE / PDF 路由可用 `?token=...`）。合同涉隐私，公网部署建议设置。

### 4. 等待构建

Render 会执行 Docker 多阶段构建：

1. Node 阶段安装前端依赖并执行 `npm run build`
2. Python 阶段安装后端依赖
3. 复制前端 `dist` 到后端 `/app/static`
4. 启动 `uvicorn app.main:app`

部署成功后，Render 会给你一个公网 URL。

## 免费部署注意事项

Render 免费服务适合演示，但不适合长期生产使用：

- 服务空闲后可能休眠，首次打开会慢
- 不配置付费磁盘时，SQLite 数据和上传文件可能在重启或重新部署后丢失
- 公开给多人使用会消耗你的 DeepSeek API 额度
- **合同文本涉隐私**：公网长期使用前先设置 `AUTH_TOKEN`，并避免把链接公开传播

## 方案 B：Docker Compose 本地/服务器部署

适合自己的电脑、实验室服务器、云服务器。

```powershell
copy .env.example .env
# 编辑 .env，填入 DEEPSEEK_API_KEY

docker compose up -d --build
```

访问：

```text
http://localhost:8006
```

> 本仓库多项目并存，宿主端口约定：contract-analyzer 固定用 **8006**（容器内仍为 8000）。

如果部署到云服务器，需要开放 8006 端口，或者用 Nginx 反向代理到 80/443。

## 方案 C：GitHub Pages + 后端服务

不推荐作为第一选择，但可以做。

结构是：

```text
GitHub Pages / Vercel / Netlify: 只放前端
Render / Railway / VPS: 放后端 API
```

这种方式需要额外配置：

- 前端 API base URL
- CORS_ORIGINS
- 登录和 SSE 跨域细节

当前项目已经支持同源部署，所以最简单的是 Render Docker 单服务。

## 常见问题

### 1. 网站打开后显示后端未配置 DeepSeek

说明线上没有设置 `DEEPSEEK_API_KEY`，或者填错了环境变量名称。

### 2. 页面能打开，但上传后失败

检查 Render 日志：

- DeepSeek Key 是否有效
- 是否超过 DeepSeek 额度
- 上传文件是否超过 `MAX_UPLOAD_MB`
- OCR 相关依赖是否安装成功

### 3. 重新部署后历史记录没了

免费/无磁盘部署使用容器临时文件系统，SQLite 和上传文件不保证长期保存。

长期使用建议：

- Render 升级并添加 persistent disk
- 或改用 PostgreSQL + 对象存储

### 4. 会不会泄露 DeepSeek Key

不会，只要你不把真实 Key 写进代码或提交到 GitHub。

前端不会拿到 DeepSeek Key；所有调用都由后端完成。
