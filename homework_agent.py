"""Read homework photos from Drive, make one explanation video per question."""
import base64, io, json, os, re, subprocess, tempfile, textwrap

import anthropic
import fitz  # PyMuPDF
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload, MediaIoBaseDownload
from gtts import gTTS
from PIL import Image, ImageDraw, ImageFont, ImageOps

INPUT = "1NXYSKuTOICWONF4Rw-TydZuqxk3wR1of"
BOOKS = "173JbT96Kk4rW1segu9C-FlCWsodOjqoR"
OUTPUT = "1YPnZi0ikutbSmQxZOyKZaU3AU_LyhfvK"
MODEL = "claude-sonnet-5-6"

drive = build("drive", "v3", credentials=Credentials(
    None,
    refresh_token=os.environ["GOOGLE_REFRESH_TOKEN"],
    client_id=os.environ["GOOGLE_CLIENT_ID"],
    client_secret=os.environ["GOOGLE_CLIENT_SECRET"],
    token_uri="https://oauth2.googleapis.com/token",
))
claude = anthropic.Anthropic()


def list_files(folder):
    files, token = [], None
    while True:
        r = drive.files().list(
            q=f"'{folder}' in parents and trashed=false",
            fields="nextPageToken, files(id,name,mimeType)",
            pageSize=200, pageToken=token).execute()
        files += r["files"]
        token = r.get("nextPageToken")
        if not token:
            return files


def download(file_id):
    buf = io.BytesIO()
    dl = MediaIoBaseDownload(buf, drive.files().get_media(fileId=file_id))
    done = False
    while not done:
        _, done = dl.next_chunk()
    return buf.getvalue()


def upload(path, name, mime):
    drive.files().create(
        body={"name": name, "parents": [OUTPUT]},
        media_body=MediaFileUpload(path, mimetype=mime)).execute()


def shrink(data):
    img = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    img.thumbnail((1568, 1568))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=85)
    return out.getvalue()


def image_block(jpeg):
    return {"type": "image", "source": {
        "type": "base64", "media_type": "image/jpeg",
        "data": base64.b64encode(jpeg).decode()}}


def ask(images, prompt):
    msg = claude.messages.create(
        model=MODEL, max_tokens=8000,
        messages=[{"role": "user", "content": [image_block(i) for i in images]
                   + [{"type": "text", "text": prompt}]}])
    text = "".join(b.text for b in msg.content if b.type == "text")
    return json.loads(text[text.find("{"):text.rfind("}") + 1])


def index_books(files):
    """Map (book, page) to a file ID, from names like 'science workbook page 12.pdf'."""
    index = {}
    for f in files:
        m = re.match(r"(.+?)[\s_-]*page[\s_-]*0*(\d+)\.pdf$", f["name"].strip(), re.I)
        if m:
            book = " ".join(m[1].lower().split())
            index[(book, int(m[2]))] = f["id"]
        else:
            print("Skipped book file with unexpected name:", f["name"])
    return index


def pick_book(wanted, page, index):
    """Use the named book; if none is named, only accept a single match."""
    matches = [b for b, p in index if p == page]
    if wanted:
        wanted = " ".join(wanted.lower().split())
        if wanted in matches:
            return wanted
        raise ValueError(f"'{wanted}' page {page} is not in Books")
    if len(matches) == 1:
        return matches[0]
    raise ValueError(
        f"Page {page}: write the book name on the homework (found: {matches})")


def page_image(file_id):
    pdf = fitz.open(stream=download(file_id), filetype="pdf")
    return shrink(pdf[0].get_pixmap(dpi=150).tobytes("png"))


def font(size):
    return ImageFont.truetype(
        "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf", size)


def draw_slide(title, lines, path):
    img = Image.new("RGB", (1280, 720), "white")
    d = ImageDraw.Draw(img)
    d.text((60, 40), title[:55], font=font(36), fill="navy")
    y = 130
    for line in lines:
        for part in textwrap.wrap(line, 62, drop_whitespace=False) or [""]:
            d.text((60, y), part, font=font(30), fill="black")
            y += 46
    img.save(path)


def make_video(slides, out, tmp):
    clips = []
    for n, s in enumerate(slides):
        png, mp3, mp4 = (f"{tmp}/{n}.{e}" for e in ("png", "mp3", "mp4"))
        draw_slide(s["title"], s["lines"], png)
        gTTS(s["narration"], lang="en", tld="co.in").save(mp3)
        subprocess.run(
            ["ffmpeg", "-y", "-loglevel", "error", "-loop", "1", "-i", png,
             "-i", mp3, "-c:v", "libx264", "-tune", "stillimage", "-r", "25",
             "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", mp4],
            check=True)
        clips.append(f"file '{mp4}'")
    with open(f"{tmp}/list.txt", "w") as f:
        f.write("\n".join(clips))
    subprocess.run(
        ["ffmpeg", "-y", "-loglevel", "error", "-f", "concat", "-safe", "0",
         "-i", f"{tmp}/list.txt", "-c", "copy", out], check=True)


def process(hw, index, done):
    photo = shrink(download(hw["id"]))
    titles = sorted({book for book, _ in index})
    plan = ask([photo], (
        "This is a child's homework note or page. List every question to be "
        "answered; treat each exercise number as a separate item. The available "
        f"books are {json.dumps(titles)}. For each question set \"book\" to the "
        "exact title from that list that the note refers to (allow short forms "
        "and spelling mistakes), or null if the note does not make it clear. "
        "Reply with JSON only: "
        '{"questions":[{"book":null,"page":152,"question":"1"}]}'))
    questions = plan["questions"]
    if not questions:
        raise ValueError("No questions found in the image")
    # Resolve every book first, so an unclear note produces no partial set
    for q in questions:
        q["page"] = int(q["page"])
        q["book"] = pick_book(q.get("book"), q["page"], index)
    pages = {}
    for q in questions:
        book, page = q["book"], q["page"]
        slug = re.sub(r"\W+", "-", book)
        name = f"{hw['id'][:6]}_{slug}_p{page}_Q{q['question']}.mp4"
        if name in done:
            continue
        if (book, page) not in pages:
            pages[(book, page)] = page_image(index[(book, page)])
        lesson = ask([pages[(book, page)]], (
            f"Explain question {q['question']} on this textbook page to a "
            "primary school child, in simple English. Cover the concept, each "
            "step and every part's answer, and check the arithmetic. If "
            "something is unreadable, say so and do not guess. Reply with "
            'JSON only: {"slides":[{"title":"","lines":[""],"narration":""}]}. '
            "Use 4 to 8 slides, at most 10 lines per slide and 60 characters "
            "per line. Draw tables with spaces and | characters."))
        with tempfile.TemporaryDirectory() as tmp:
            make_video(lesson["slides"], f"{tmp}/out.mp4", tmp)
            upload(f"{tmp}/out.mp4", name, "video/mp4")
        print("Saved", name)


def main():
    index = index_books(list_files(BOOKS))
    done = {f["name"] for f in list_files(OUTPUT)}
    failed = False
    for hw in list_files(INPUT):
        marker = f"done_{hw['id']}.txt"
        if not hw["mimeType"].startswith("image/") or marker in done:
            continue
        try:
            process(hw, index, done)
            with tempfile.NamedTemporaryFile("w", delete=False) as f:
                f.write(hw["name"])
            upload(f.name, marker, "text/plain")
        except Exception as e:
            print(f"Failed on {hw['name']}: {e}")
            failed = True
    if failed:
        raise SystemExit(1)  # GitHub emails you about failed runs


if __name__ == "__main__":
    main()
