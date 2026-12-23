-- 手工初始化脚本（未被 docker-compose 自动执行：compose 由 mysql 镜像按
-- MYSQL_DATABASE / MYSQL_USER / MYSQL_PASSWORD 环境变量建库建用户）。
-- 手工使用前把下方 CHANGE_THIS_PASSWORD 替换为部署环境 MYSQL_PASSWORD
-- 的真实值（并按需对齐库名/用户名与 MYSQL_DATABASE / MYSQL_USER），
-- 替换后的文件不要提交回仓库。
-- 创建数据库
CREATE DATABASE IF NOT EXISTS aitestdb CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;

-- 使用数据库
USE aitestdb;

-- 创建用户（可选）
CREATE USER IF NOT EXISTS 'aitest'@'%' IDENTIFIED BY 'CHANGE_THIS_PASSWORD';
GRANT ALL PRIVILEGES ON aitestdb.* TO 'aitest'@'%';
FLUSH PRIVILEGES;

-- 显示数据库信息
SELECT 'Database initialized successfully' as message;