from datetime import date
from pathlib import Path
import anthropic

TOPIC = "simple cooking tips for students"

folder = Path(__file__).parent
history = folder / "titles.txt"
old = history.read_text(encoding="utf-8") if history.exists() else ""

reply = anthropic.Anthropic().messages.create(
    model="claude-sonnet-5-6",
    max_tokens=4000,
    messages=[{"role": "user", "content":
        f"My YouTube channel is about {TOPIC}. Write one new video: "
        "title on the first line, then description, then a 60-second script. "
        f"Don't repeat these titles:\n{old}"}],
)

text = "".join(b.text for b in reply.content if b.type == "text")
(folder / f"video_{date.today()}.txt").write_text(text, encoding="utf-8")
with history.open("a", encoding="utf-8") as f:
    f.write(text.strip().split("\n")[0] + "\n")
print(text)
