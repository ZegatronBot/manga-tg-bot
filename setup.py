from setuptools import setup

setup(
    name="manga-telegram-bot",
    version="2.0.0",
    description="Minimal Telegram bot that sends olympustaff manga chapters as PDFs",
    packages=["agents", "agents.api_integration", "agents.download_manager"],
    py_modules=["main"],
    package_dir={"": "src"},
    install_requires=[
        "requests>=2.28.0",
        "beautifulsoup4>=4.11.0",
        "Pillow>=9.3.0",
        "reportlab>=3.6.0",
        "python-telegram-bot>=20.0",
    ],
    python_requires=">=3.10",
    entry_points={
        "console_scripts": [
            "manga-bot=main:main",
        ],
    },
)
