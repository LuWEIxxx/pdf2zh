# PDF 翻译工具

个人开发者：**Linw**

基于 [PDFMathTranslate-next](https://github.com/PDFMathTranslate/PDFMathTranslate-next)
封装的本地 PDF 翻译工具，支持 Windows 一键部署、Web 界面、CLI 和 Docker。

项目程序位于 [pdf-translator](pdf-translator/) 目录。Windows 用户进入该目录后：

1. 首次使用双击 `一键配置环境.cmd`。
2. 配置成功后双击 `启动服务(自动打开浏览器).cmd`。
3. 在浏览器中上传 PDF 并开始翻译。
4. 使用 `重启服务.cmd` 或 `关闭服务.cmd` 管理后台服务。

完整安装、服务说明和故障排查请阅读
[pdf-translator/README.md](pdf-translator/README.md)。
