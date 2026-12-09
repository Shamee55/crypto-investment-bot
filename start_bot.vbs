Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = "C:\Users\jhona\OneDrive\Documentos\Botcripto\crypto-investment-bot"
WshShell.Run "cmd /c python main.py > bot.log 2>&1", 0, False
