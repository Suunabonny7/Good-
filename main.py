import asyncio
import os
import pty
import select
import signal
import shlex
import zipfile
import aiofiles
from datetime import datetime
from aiogram import Bot, Dispatcher, types
from aiogram.filters import Command
from aiogram.types import FSInputFile, BufferedInputFile
from aiogram import F
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage

TOKEN = "8013802329:AAHpiTtWYO00c-EBTZhaUoHDpQmp6_q4vFU"
ALLOWED_USER_ID = 6716407197

bot = Bot(token=BOT_TOKEN)
storage = MemoryStorage()
dp = Dispatcher(storage=storage)

class SessionStates(StatesGroup):
    in_session = State()

user_sessions = {}  # {user_id: {'proc': proc, 'fd': master_fd, 'output_task': task, 'last_msg': msg_id, 'buffer': '', 'start_time': dt}}

async def read_output(fd, user_id):
    buffer = ""
    last_edit = datetime.now()
    message_sent = False
    msg = None
    
    while True:
        ready, _, _ = select.select([fd], [], [], 0.1)
        if ready:
            try:
                data = os.read(fd, 1024)
                if not data:
                    break
                text = data.decode('utf-8', errors='ignore')
                buffer += text
                
                # Chunk and edit live
                if len(buffer) > 3000 or (datetime.now() - last_edit).seconds > 2:
                    lines = buffer[-3800:]  # Keep recent for edit
                    display = f"[SESSION ACTIVE]\n{lines.replace('`', 'ˋ')}"
                    if msg:
                        try:
                            await bot.edit_message_text(chat_id=user_id, message_id=user_sessions[user_id]['last_msg'], text=display, parse_mode="Markdown")
                        except:
                            pass  # If too different, ignore
                    else:
                        msg = await bot.send_message(user_id, display, parse_mode="Markdown")
                        user_sessions[user_id]['last_msg'] = msg.message_id
                        message_sent = True
                    buffer = buffer[-3800:]  # Trim old
                    last_edit = datetime.now()
            except OSError:
                break
        
        if (datetime.now() - user_sessions[user_id]['start_time']).seconds > 1800:  # 30min timeout
            await bot.send_message(user_id, "🚨 Session auto-killed (30min timeout)")
            break
    
    # Final output
    if buffer:
        final = f"[SESSION ENDED]\n{buffer.replace('`', 'ˋ')}"
        chunks = [final[i:i+4090] for i in range(0, len(final), 4090)]
        for chunk in chunks:
            await bot.send_message(user_id, chunk)
    
    await cleanup_session(user_id)

async def cleanup_session(user_id):
    if user_id in user_sessions:
        sess = user_sessions[user_id]
        if 'proc' in sess and sess['proc']:
            sess['proc'].kill()
        if 'output_task' in sess:
            sess['output_task'].cancel()
        os.close(sess['fd'])
        del user_sessions[user_id]

@dp.message(Command("shell_start"))
async def start_shell(message: types.Message, state: FSMContext):
    if message.from_user.id != ALLOWED_USER_ID:
        return
    if message.from_user.id in user_sessions:
        await message.reply("🔥 Session already running! /shell_stop first.")
        return
    
    await message.reply("🚀 PTY Session started! Send commands, reply to output for input on prompts.\nType 'exit' to stop.")
    
    master_fd, slave_fd = pty.openpty()
    proc = await asyncio.create_subprocess_shell(
        "/bin/bash",
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        preexec_fn=os.setsid
    )
    
    output_task = asyncio.create_task(read_output(master_fd, message.from_user.id))
    
    user_sessions[message.from_user.id] = {
        'proc': proc,
        'fd': master_fd,
        'output_task': output_task,
        'last_msg': None,
        'buffer': '',
        'start_time': datetime.now()
    }
    
    await state.set_state(SessionStates.in_session)

@dp.message(Command("shell_stop"))
async def stop_shell(message: types.Message, state: FSMContext):
    if message.from_user.id != ALLOWED_USER_ID:
        return
    await cleanup_session(message.from_user.id)
    await message.reply("🛑 Session stopped.")
    await state.clear()

@dp.message(F.reply_to_message & SessionStates.in_session)
async def handle_input(message: types.Message):
    if message.from_user.id != ALLOWED_USER_ID:
        return
    if message.from_user.id not in user_sessions:
        return
    
    input_text = message.text + "\n"
    os.write(user_sessions[message.from_user.id]['fd'], input_text.encode())

@dp.message(SessionStates.in_session)
async def handle_command(message: types.Message):
    if message.from_user.id != ALLOWED_USER_ID:
        return
    if message.text.lower() == "exit":
        await stop_shell(message, dp.current_state())
        return
    
    cmd = message.text + "\n"
    os.write(user_messages[message.from_user.id]['fd'], cmd.encode())

# Enhanced /get2 - Zip folder or files
@dp.message(Command("get2"))
async def zip_and_send(message: types.Message):
    if message.from_user.id != ALLOWED_USER_ID:
        return
    args = message.text.split(maxsplit=1)
    if len(args) < 2:
        await message.reply("Usage: /get2 <folder_or_file1 file2 ...>")
        return
    
    path = args[1]
    zip_name = "archive.zip"
    with zipfile.ZipFile(zip_name, 'w', zipfile.ZIP_DEFLATED) as zf:
        if os.path.isdir(path):
            for root, _, files in os.walk(path):
                for f in files:
                    full = os.path.join(root, f)
                    zf.write(full, os.path.relpath(full, os.path.dirname(path)))
        else:
            paths = shlex.split(path)
            for p in paths:
                zf.write(p, os.path.basename(p))
    
    await bot.send_document(message.chat.id, FSInputFile(zip_name))
    os.remove(zip_name)

# /upload handler (reply to file)
@dp.message(F.document)
async def upload_file(message: types.Message):
    if message.from_user.id != ALLOWED_USER_ID:
        return
    file = await bot.get_file(message.document.file_id)
    await bot.download_file(file.file_path, message.document.file_name)
    await message.reply(f"Uploaded: {message.document.file_name}")

# Simple /py exec
@dp.message(Command("py"))
async def exec_py(message: types.Message):
    if message.from_user.id != ALLOWED_USER_ID:
        return
    code = message.text[len("/py "):]
    try:
        exec(code)
        await message.reply("✅ Python code executed.")
    except Exception as e:
        await message.reply(f"❌ Error: {str(e)}")

async def main():
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())