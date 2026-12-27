Output start.gif
Set Shell bash
Set FontFamily "DejaVu Sans Mono"
Set FontSize 14
Set Width 1126
Set Height 696
Set Padding 10
Set Theme "Catppuccin Mocha"
Hide
Type "new-world billing-api && cp /make/stories/team.json ~/story.json && cd ~/work/billing-api && exec tmux -L demo new-session -s work"
Enter
Sleep 3s
Type "stty size > size.txt; collab name ann; clear"
Enter
Sleep 3s
Show
Type "collab"
Enter
Sleep 4s
Screenshot plan.png
Enter
Wait+Screen@60s /NEEDS YOU/
Sleep 35s
Screenshot dash.png
Sleep 1s
Ctrl+b
Type "1"
Sleep 4s
Ctrl+b
Type "2"
Sleep 4s
Ctrl+b
Type "0"
Sleep 3s
