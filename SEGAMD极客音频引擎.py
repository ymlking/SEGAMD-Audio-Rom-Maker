#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# 编译命令: pyinstaller --noconsole --onefile --name "SEGAMD极客音频引擎" "SEGAMD极客音频引擎.py"

import os
import sys
import struct
import subprocess
import threading
import math
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

CREATE_NO_WINDOW = 0x08000000 if sys.platform == 'win32' else 0

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:
    import tkinter.messagebox as msg
    msg.showerror("缺少依赖库", "请先在命令行运行：\npip install pillow\n以支持中文 UI 界面生成！")
    exit()

if getattr(sys, 'frozen', False):
    BASE_DIR = os.path.dirname(sys.executable)
else:
    BASE_DIR = os.path.dirname(os.path.abspath(__file__))

SRC_DIR = os.path.join(BASE_DIR, "src")

FFMPEG_EXE = os.path.join(SRC_DIR, "ffmpeg.exe")
ASM_COMPILER = os.path.join(SRC_DIR, "asm68k.exe")
ASM_TEMP_SOURCE = os.path.join(SRC_DIR, "temp_md_pcm.asm")
ASM_OUTPUT = os.path.join(SRC_DIR, "md_pcm_compiled.bin")
RAW_AUDIO_OUTPUT = os.path.join(SRC_DIR, "temp_audio.raw")

BANK_SIZE = 512 * 1024
NTSC_CLOCK = 7670454
PAL_CLOCK = 7600489

class MDAudioBuilder(tk.Tk):
    
    # 彻底告别臃肿的开销，紧凑循环实际消耗（含 Z80 总线 Wait States 物理延迟）
    BASE_CYCLES_DYNAMIC = 88 
    BASE_CYCLES_STATIC = 92

    # 全新：终极真机实测物理基准校准频率 (NTSC/PAL 混合收敛)
    NTSC_DYNAMIC_LUT = {
        11882: 638,
        15886: 479,
        21871: 348,
        23809: 320,
        27841: 274,
        32086: 238,
        37885: 202,
        44074: 174,
        48588: 158
    }   
    NTSC_STATIC_LUT = {
        11882: 638,
        15886: 479,
        21871: 348,
        23809: 320,
        27841: 274,
        32086: 238,
        37885: 202,
        44074: 174,
        48588: 158
    }
    PAL_DYNAMIC_LUT = {
        11882: 638,
        15886: 479,
        21871: 348,
        23809: 320,
        27841: 274,
        32086: 238,
        37885: 202,
        44074: 174,
        48588: 158
    }
    PAL_STATIC_LUT = {
        11882: 638,
        15886: 479,
        21871: 348,
        23809: 320,
        27841: 274,
        32086: 238,
        37885: 202,
        44074: 174,
        48588: 158
    }

    # 针对 PAL 物理特性的独立微调 (正数减速，负数提速) 消除 VBlank 非线性干扰
    PAL_CYCLE_ADJUSTMENTS = {
        11882: -0.8009, 
        37885: 0.1708,  
        48588: 0.1336   
    }
    
    def __init__(self):
        super().__init__()
        self.title("SEGA MD 极客音频引擎 (双轨物理校准 终极版)")
        self.geometry("680x610")  
        self.resizable(False, False)
        self.config(bg="#F5F5F7") 

        self.audio_path_var = tk.StringVar()
        self.dynamic_time_var = tk.BooleanVar(value=True) 
        self.cleanup_var = tk.BooleanVar(value=True) 
        self.freq_var = tk.StringVar(value="32086")  
        self.mono_mode = tk.StringVar(value="复合单声道")
        self.rom_size_var = tk.StringVar(value="8MB") 
        
        self.artist_var = tk.StringVar(value="")
        self.title_var = tk.StringVar(value="")
        self.info_var = tk.StringVar()

        self.freq_var.trace_add("write", self.on_freq_changed)
        self.dynamic_time_var.trace_add("write", self.on_mode_changed)
        self.artist_var.trace_add("write", lambda *args: self.limit_text_gbk(self.artist_var))
        self.title_var.trace_add("write", lambda *args: self.limit_text_gbk(self.title_var))

        self.create_widgets()
        self.refresh_dropdown_gears()
        self.gear_lock_ui_state()

    @staticmethod
    def calculate_physical_gear(nominal_freq, is_dynamic, clock_rate=NTSC_CLOCK):
        if clock_rate == NTSC_CLOCK:
            active_lut = MDAudioBuilder.NTSC_DYNAMIC_LUT if is_dynamic else MDAudioBuilder.NTSC_STATIC_LUT
        else:
            active_lut = MDAudioBuilder.PAL_DYNAMIC_LUT if is_dynamic else MDAudioBuilder.PAL_STATIC_LUT
            
        if nominal_freq in active_lut:
            return nominal_freq, active_lut[nominal_freq]
        else:
            closest_freq = min(active_lut.keys(), key=lambda k: abs(k - nominal_freq))
            return closest_freq, active_lut[closest_freq]

    @staticmethod
    def resolve_padding(pad_target):
        if pad_target < 18:
            y = pad_target // 4
            return 0, y, y * 4
            
        target = pad_target - 18
        best_loss = 999
        best_x, best_y = 0, 0
        
        for x in range(target // 10, -1, -1):
            rem = target - (x * 10)
            y = rem // 4
            loss = rem % 4
            
            if loss < best_loss:
                best_loss = loss
                best_x = x
                best_y = y
                if loss == 0:
                    break
                    
        actual_pad = 18 + (best_x * 10) + (best_y * 4)
        return best_x, best_y, actual_pad
        
    def refresh_dropdown_gears(self):
        is_dynamic = self.dynamic_time_var.get()
        active_lut = self.NTSC_DYNAMIC_LUT if is_dynamic else self.NTSC_STATIC_LUT
        precise_gears = [str(k) for k in sorted(active_lut.keys())]
        self.freq_cb['values'] = precise_gears

    def on_mode_changed(self, *args):
        current_index = self.freq_cb.current()
        self.refresh_dropdown_gears()
        new_values = self.freq_cb['values']
        if current_index == -1: current_index = 3 
        safe_index = min(current_index, len(new_values) - 1)
        self.freq_var.set(new_values[safe_index])
        self.freq_cb.current(safe_index)
        self.gear_lock_ui_state()

    def on_freq_changed(self, *args):
        self.gear_lock_ui_state()

    def gear_lock_ui_state(self):
        try:
            raw_val = self.freq_var.get()
            if not raw_val.isdigit(): return
            is_dynamic = self.dynamic_time_var.get()
            mode_str = "动态走秒" if is_dynamic else "静态时间"
            if raw_val in self.freq_cb['values']:
                self.info_var.set(f"PCM {raw_val}Hz [{mode_str}]")
                return
            nominal = int(raw_val)
            true_freq, _ = self.calculate_physical_gear(nominal, is_dynamic, NTSC_CLOCK)
            if nominal != true_freq: self.freq_var.set(str(true_freq))
            self.info_var.set(f"PCM {true_freq}Hz [{mode_str}]")
        except Exception:
            pass

    def limit_text_gbk(self, var, byte_limit=28):
        s = var.get()
        encoded = s.encode('gbk', errors='ignore')
        if len(encoded) > byte_limit:
            var.set(encoded[:byte_limit].decode('gbk', errors='ignore'))

    def create_widgets(self):
        font_label = ("Microsoft YaHei", 10)
        
        frame_file = tk.Frame(self, bg="#F5F5F7")
        frame_file.place(x=20, y=20, width=640, height=45)
        
        tk.Label(frame_file, text="源音频文件:", font=font_label, bg="#F5F5F7").place(x=0, y=5)
        tk.Entry(frame_file, textvariable=self.audio_path_var, width=62, font=("Consolas", 9)).place(x=90, y=6)
        tk.Button(frame_file, text="浏览...", command=self.browse_audio, width=8).place(x=545, y=3)

        frame_hw = tk.LabelFrame(self, text=" 硬件级参数 ", font=font_label, bg="#F5F5F7", fg="#555")
        frame_hw.place(x=20, y=75, width=640, height=100)
        
        tk.Label(frame_hw, text="物理采样:", font=font_label, bg="#F5F5F7").place(x=10, y=15)
        self.freq_cb = ttk.Combobox(frame_hw, textvariable=self.freq_var, state="readonly", width=8)
        self.freq_cb.place(x=75, y=16)

        tk.Label(frame_hw, text="声道模式:", font=font_label, bg="#F5F5F7").place(x=175, y=15)
        self.mono_cb = ttk.Combobox(frame_hw, textvariable=self.mono_mode, state="readonly", width=12)
        self.mono_cb.place(x=245, y=16)
        self.mono_cb['values'] = ["复合单声道", "仅左声道", "仅右声道"]

        tk.Label(frame_hw, text="ROM 限制:", font=font_label, bg="#F5F5F7").place(x=365, y=15)
        self.rom_cb = ttk.Combobox(frame_hw, textvariable=self.rom_size_var, state="readonly", width=8)
        self.rom_cb.place(x=435, y=16)
        self.rom_cb['values'] = ["4MB", "7MB", "7.5MB", "8MB", "12MB", "15MB"]

        tk.Checkbutton(frame_hw, text="时间动态显示", variable=self.dynamic_time_var, 
                       bg="#F5F5F7", font=font_label).place(x=10, y=45)
        
        tk.Checkbutton(frame_hw, text="清理临时文件", variable=self.cleanup_var, 
                       bg="#F5F5F7", font=font_label).place(x=175, y=45)

        frame_ui = tk.LabelFrame(self, text=" MD 屏幕显示内容 (自动排版) ", font=font_label, bg="#F5F5F7", fg="#555")
        frame_ui.place(x=20, y=195, width=640, height=130)
        
        tk.Label(frame_ui, text="艺 术 家:", font=font_label, bg="#F5F5F7").place(x=20, y=15)
        tk.Entry(frame_ui, textvariable=self.artist_var, width=22, font=("Microsoft YaHei", 10)).place(x=90, y=15)
        
        tk.Label(frame_ui, text="歌曲名称:", font=font_label, bg="#F5F5F7").place(x=320, y=15)
        tk.Entry(frame_ui, textvariable=self.title_var, width=22, font=("Microsoft YaHei", 10)).place(x=390, y=15)

        tk.Label(frame_ui, text="歌曲信息:", font=font_label, bg="#F5F5F7").place(x=20, y=65)
        tk.Entry(frame_ui, textvariable=self.info_var, width=54, font=("Microsoft YaHei", 10, "bold"), 
                 state='readonly', readonlybackground="#E8E8E8", fg="#333").place(x=90, y=65)

        self.build_btn = tk.Button(self, text="⚡ 智 能 编 译 ROM", bg="#0078D7", fg="white", 
                                   font=("Microsoft YaHei", 13, "bold"), bd=0, cursor="hand2",
                                   command=self.start_build_thread)
        self.build_btn.place(x=20, y=345, width=640, height=50)

        tk.Label(self, text="构建日志:", font=font_label, bg="#F5F5F7").place(x=20, y=410)
        self.log_box = scrolledtext.ScrolledText(self, width=87, height=10, bg="#1E1E1E", fg="#00FF00", font=("Consolas", 9), bd=0)
        self.log_box.place(x=20, y=435)

    def log(self, text):
        self.log_box.insert(tk.END, text + "\n")
        self.log_box.see(tk.END)
        self.update_idletasks()

    def browse_audio(self):
            filepath = filedialog.askopenfilename(filetypes=[("Audio", "*.mp3 *.wav *.flac")])
            if filepath: 
                self.audio_path_var.set(os.path.normpath(filepath))
                base_name = os.path.basename(filepath)
                name_no_ext = os.path.splitext(base_name)[0]  
                
                if " - " in name_no_ext:
                    parts = name_no_ext.split(" - ", 1)
                    self.artist_var.set(parts[0].strip())
                    self.title_var.set(parts[1].strip())
                elif "-" in name_no_ext:
                    parts = name_no_ext.split("-", 1)
                    self.artist_var.set(parts[0].strip())
                    self.title_var.set(parts[1].strip())
                else:
                    self.artist_var.set("未知艺术家")
                    self.title_var.set(name_no_ext.strip())

    def generate_ui_data(self, display_seconds, is_dynamic):
        img = Image.new('L', (320, 224), color=0)
        draw = ImageDraw.Draw(img)

        fonts_to_try = ['font.otf', 'font.ttc', 'font.ttf', 'simhei.ttf', 'msyh.ttc', 'simsun.ttc', 'arial.ttf']
        font_main = None
        for f in fonts_to_try:
            try:
                src_font_path = os.path.join(SRC_DIR, f)
                if os.path.exists(src_font_path):
                    font_main = ImageFont.truetype(src_font_path, 16)
                    font_title = ImageFont.truetype(src_font_path, 16)
                    break
                else:
                    font_main = ImageFont.truetype(f, 16)
                    font_title = ImageFont.truetype(f, 16)
                    break
            except IOError:
                continue
                
        if font_main is None:
            font_main = ImageFont.load_default()
            font_title = font_main

        title_text = "MEGADRIVE 8BIT PCM 音频播放器"
        try: w1 = int(draw.textlength(title_text, font=font_title))
        except: w1 = 260
        draw.text(((320 - w1) // 2, 10), title_text, font=font_title, fill=255)
        
        sign_text = "MADE BY YMLKING VER 260911"
        try: w2 = int(draw.textlength(sign_text, font=font_main))
        except: w2 = 200
        draw.text(((320 - w2) // 2, 30), sign_text, font=font_main, fill=255)
        
        draw.line((16, 52, 304, 52), fill=255, width=1)
        draw.text((16, 64),  "艺术家", font=font_main, fill=255)
        draw.text((16, 96),  "歌曲名称", font=font_main, fill=255)
        draw.text((16, 128), "歌曲时长", font=font_main, fill=255)
        draw.text((16, 160), "歌曲信息", font=font_main, fill=255)
        draw.text((80, 64),  ":", font=font_main, fill=255)
        draw.text((80, 96),  ":", font=font_main, fill=255)
        draw.text((80, 128), ":", font=font_main, fill=255)
        draw.text((80, 160), ":", font=font_main, fill=255)
        draw.text((96, 64),  self.artist_var.get(), font=font_main, fill=255)
        draw.text((96, 96),  self.title_var.get(), font=font_main, fill=255)
        draw.text((96, 160), self.info_var.get(), font=font_main, fill=255)

        total_seconds = display_seconds
        m = total_seconds // 60
        s = total_seconds % 60
        if is_dynamic:
            draw.text((96, 128), "00:00", font=font_main, fill=255)                 
            draw.text((140, 128), f" / {m:02d}:{s:02d}", font=font_main, fill=255)   
        else:
            draw.text((96, 128), f"{m:02d}:{s:02d}", font=font_main, fill=255)

        btn_texts = ["[A] 播放", "[B] 暂停", "[C] 停止"]
        btn_centers = [53, 160, 267] 
        for txt, cx in zip(btn_texts, btn_centers):
            try: w = int(draw.textlength(txt, font=font_main))
            except: w = 70
            draw.text((cx - w // 2, 195), txt, font=font_main, fill=255)

        pixels = img.load()
        tiles = bytearray()
        tilemap = []
        tile_dict = {}
        tile_idx = 0

        empty_block = tuple(bytearray(32))
        tile_dict[empty_block] = 0
        tiles.extend(empty_block)
        tile_idx = 1
        threshold = 190

        for ty in range(28):
            for tx in range(40):
                block_data = bytearray(32)
                for y in range(8):
                    for x in range(8):
                        px = pixels[tx*8 + x, ty*8 + y]
                        color = 15 if px > threshold else 0
                        byte_idx = y * 4 + (x // 2)
                        if x % 2 == 0: block_data[byte_idx] |= (color << 4)
                        else: block_data[byte_idx] |= color
                block_tuple = tuple(block_data)
                if block_tuple not in tile_dict:
                    tile_dict[block_tuple] = tile_idx
                    tiles.extend(block_data)
                    tile_idx += 1
                tilemap.append(tile_dict[block_tuple])
            for tx in range(24): tilemap.append(0)

        digit_base_idx = tile_idx
        for char in "0123456789:":
            char_img = Image.new('L', (8, 16), color=0)
            c_draw = ImageDraw.Draw(char_img)
            try: cw = int(c_draw.textlength(char, font=font_main))
            except: cw = 8
            c_draw.text((max(0, (8 - cw) // 2), 0), char, font=font_main, fill=255)
            c_pixels = char_img.load()
            for cy in range(2): 
                block_data = bytearray(32)
                for y in range(8):
                    for x in range(8):
                        color = 15 if c_pixels[x, cy*8 + y] > threshold else 0
                        byte_idx = y * 4 + (x // 2)
                        if x % 2 == 0: block_data[byte_idx] |= (color << 4)
                        else: block_data[byte_idx] |= color
                tiles.extend(block_data)
                tile_idx += 1

        tiny_font = {
            'J': [0x1E, 0x06, 0x06, 0x06, 0x06, 0x66, 0x3C, 0x00], 'A': [0x3C, 0x66, 0x66, 0x7E, 0x66, 0x66, 0x66, 0x00],
            'P': [0xFC, 0x66, 0x66, 0xFC, 0x60, 0x60, 0x60, 0x00], 'U': [0x66, 0x66, 0x66, 0x66, 0x66, 0x66, 0x3C, 0x00],
            'S': [0x3C, 0x60, 0x60, 0x3C, 0x06, 0x06, 0x3C, 0x00], 'E': [0x7E, 0x60, 0x60, 0x7C, 0x60, 0x60, 0x7E, 0x00],
            'N': [0x66, 0x76, 0x7E, 0x7E, 0x6E, 0x66, 0x66, 0x00], 'T': [0x7E, 0x18, 0x18, 0x18, 0x18, 0x18, 0x18, 0x00],
            'C': [0x3C, 0x66, 0x60, 0x60, 0x60, 0x66, 0x3C, 0x00], 'L': [0x60, 0x60, 0x60, 0x60, 0x60, 0x60, 0x7E, 0x00],
            'H': [0x66, 0x66, 0x66, 0x7E, 0x66, 0x66, 0x66, 0x00], 'Z': [0x7E, 0x06, 0x0C, 0x18, 0x30, 0x60, 0x7E, 0x00],
            '0': [0x3C, 0x66, 0x6E, 0x76, 0x66, 0x66, 0x3C, 0x00], '5': [0x7E, 0x60, 0x7C, 0x06, 0x06, 0x66, 0x3C, 0x00],
            '6': [0x3C, 0x60, 0x7C, 0x66, 0x66, 0x66, 0x3C, 0x00], ' ': [0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00]
        }

        tiny_dict = {}
        def append_8x8_char(char):
            nonlocal tile_idx
            if char in tiny_dict:
                return tiny_dict[char]
            lines = tiny_font[char]
            block_data = bytearray(32)
            for y in range(8):
                row_val = lines[y]
                for x in range(8):
                    if (row_val >> (7 - x)) & 1:
                        byte_idx = y * 4 + (x // 2)
                        if x % 2 == 0: block_data[byte_idx] |= 0xF0
                        else: block_data[byte_idx] |= 0x0F
            tiles.extend(block_data)
            tiny_dict[char] = tile_idx
            tile_idx += 1
            return tiny_dict[char]

        for c in tiny_font.keys(): append_8x8_char(c)

        asm_out = "UITiles:\n"
        for i in range(0, len(tiles), 4):
            val = struct.unpack_from(">I", tiles, i)[0]
            asm_out += f"    dc.l ${val:08X}\n"
        asm_out += "UITilesEnd:\n\nUIMap:\n"
        for i in range(0, len(tilemap), 8):
            chunk = tilemap[i:i+8]
            asm_out += "    dc.w " + ", ".join([f"${v:04X}" for v in chunk]) + "\n"
        asm_out += "UIMapEnd:\n\n"

        if is_dynamic:
            asm_out += "TensU:\n" + "".join([f"    dc.w ${digit_base_idx + (i // 10) * 2:04X}\n" for i in range(60)])
            asm_out += "TensL:\n" + "".join([f"    dc.w ${digit_base_idx + (i // 10) * 2 + 1:04X}\n" for i in range(60)])
            asm_out += "UnitsU:\n" + "".join([f"    dc.w ${digit_base_idx + (i % 10) * 2:04X}\n" for i in range(60)])
            asm_out += "UnitsL:\n" + "".join([f"    dc.w ${digit_base_idx + (i % 10) * 2 + 1:04X}\n" for i in range(60)])

        return asm_out, digit_base_idx, m, s, tiny_dict

    def get_pad_asm(self, pad_cycles, label_name):
        if pad_cycles < 0: raise ValueError(f"频率过高，超出真机极限！(缺失 {pad_cycles} 周期)")
        x, y, _ = self.resolve_padding(pad_cycles + 18)
        asm = ""
        if pad_cycles >= 18 or x > 0:
            asm += f"    moveq   #{x}, d7\n{label_name}:\n    dbra    d7, {label_name}\n"
        if y > 0: 
            asm += "    nop\n" * y
        return asm

    def start_build_thread(self):
        if not self.audio_path_var.get(): 
            messagebox.showwarning("提示", "请先选择源音频文件！")
            return
        
        if not os.path.exists(FFMPEG_EXE):
            messagebox.showerror("环境错误", f"找不到 FFmpeg 引擎！\n请确保 {FFMPEG_EXE} 存在。")
            return
        if not os.path.exists(ASM_COMPILER):
            messagebox.showerror("环境错误", f"找不到汇编编译器！\n请确保 {ASM_COMPILER} 存在。")
            return

        self.build_btn.config(state=tk.DISABLED, text="⚙ 编 译 中 ...")
        self.log_box.delete(1.0, tk.END)
        threading.Thread(target=self.build_process, daemon=True).start()

    def build_process(self):
            try:
                audio_in = self.audio_path_var.get()
                nominal_freq = int(self.freq_var.get())
                is_dynamic = self.dynamic_time_var.get()
                
                # --- [实测对齐算法] FFmpeg 使用实测物理赫兹，汇编补偿保留理论时钟比例 ---
                
                # 1. 提取实测物理频率（即字典的 Key，如 11882）与名义周期 (如 638)
                ntsc_actual_hz_empirical, ntsc_target_cycles = self.calculate_physical_gear(nominal_freq, is_dynamic, NTSC_CLOCK)
                ntsc_nominal = ntsc_actual_hz_empirical 
                
                # 2. 计算 NTSC 垫片（汇编代码）
                ntsc_base_overhead = self.BASE_CYCLES_DYNAMIC if is_dynamic else self.BASE_CYCLES_STATIC
                _, _, ntsc_pad_with_18 = self.resolve_padding((ntsc_target_cycles - ntsc_base_overhead) + 18)
                ntsc_actual_cycles = ntsc_base_overhead + (ntsc_pad_with_18 - 18)
                
                # [核心修复] 3. 恢复 PAL 与 NTSC 的一致性并叠加微调
                ntsc_theoretical_hz = NTSC_CLOCK / ntsc_actual_cycles
                pal_exact_cycles = PAL_CLOCK / ntsc_theoretical_hz
                
                # 注入 PAL 的真机亚周期非线性修正
                adj_str = ""
                if ntsc_actual_hz_empirical in self.PAL_CYCLE_ADJUSTMENTS:
                    pal_exact_cycles += self.PAL_CYCLE_ADJUSTMENTS[ntsc_actual_hz_empirical]
                    adj_str = f" (含真机非线性修正: {self.PAL_CYCLE_ADJUSTMENTS[ntsc_actual_hz_empirical]:+.4f} 周期)"
                
                # 4. PAL 基础垫片计算 (保持不变)
                pal_base_cycles = 2 * int(math.floor(pal_exact_cycles / 2.0))
                cycle_diff = pal_exact_cycles - pal_base_cycles
                
                pal_dda_frac = int(round((cycle_diff / 2.0) * 65536))
                if pal_dda_frac >= 65536:
                    pal_dda_frac = 0
                    pal_base_cycles += 2

                # 5. FFmpeg 重采样强制使用测出的绝对真实赫兹！
                resample_hz = int(round(ntsc_actual_hz_empirical))
                
                self.log(f"[*] 硬件时钟齿轮真机级校准完成:")
                self.log(f"    -> NTSC 物理实测回放率: {resample_hz} Hz (理论基准 {ntsc_actual_cycles} 周期)")
                self.log(f"    -> PAL  抖动补偿对齐至: {resample_hz} Hz (理论基准 {pal_base_cycles} 周期){adj_str}")

                audio_basename = os.path.splitext(os.path.basename(audio_in))[0]
                safe_title = "".join(c for c in audio_basename if c not in r'\/:*?"<>|')
                if not safe_title: safe_title = "Unnamed_Track"
                mode_str = "动态走秒" if is_dynamic else "静态时间"
                rom_out = os.path.join(BASE_DIR, f"{safe_title}_{ntsc_nominal}Hz_{mode_str}.bin")

                active_asm_template = os.path.join(SRC_DIR, "md_pcm_dy_time.asm" if is_dynamic else "md_pcm_st_time.asm")
                if not os.path.exists(active_asm_template):
                    raise Exception(f"找不到底层模板文件：{active_asm_template}")

                self.log(f"[*] [1/5] FFmpeg 预处理音频数据...")
                mode = self.mono_mode.get()
                af_cmd = []
                if mode == "仅左声道": af_cmd = ["-filter:a", "pan=mono|c0=FL"]
                elif mode == "仅右声道": af_cmd = ["-filter:a", "pan=mono|c0=FR"]
                    
                ff_cmd = [FFMPEG_EXE, "-y", "-i", audio_in] + af_cmd + [
                    "-f", "u8", "-acodec", "pcm_u8", "-ar", str(resample_hz), "-ac", "1", RAW_AUDIO_OUTPUT
                ]
                              
                subprocess.run(ff_cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
                audio_size = os.path.getsize(RAW_AUDIO_OUTPUT)
                
                # === 【真正的完美防溢出截断】 ===
                rom_mb_val = float(self.rom_size_var.get().replace("MB", ""))
                max_audio_size = int(rom_mb_val * 1024 * 1024) - BANK_SIZE 
                
                # 核心改动：计算最大容量内，能装下多少个“完整的秒”
                max_logic_seconds = max_audio_size // resample_hz
                safe_max_audio_size = max_logic_seconds * resample_hz  # 这是一把绝对安全的“对齐刀”
                
                if audio_size > safe_max_audio_size:
                    self.user_ans = False
                    self.wait_event = threading.Event()
                    def ask_user():
                        msg = f"音频文件过大！\n\n转换后大小: {audio_size / (1024*1024):.2f} MB\n当前设定 ROM 空间: {max_audio_size / (1024*1024):.2f} MB\n\n是否自动截断尾部音频并继续？"
                        self.user_ans = messagebox.askyesno("容量警告", msg)
                        self.wait_event.set()
                    self.after(0, ask_user)
                    self.wait_event.wait()
                    if not self.user_ans:
                        self.log("[!] 编译已中止：用户取消。")
                        self.build_btn.config(state=tk.NORMAL, text="⚡ 智 能 编 译 ROM")
                        return
                    
                    # 按照"完整的秒"进行绝对安全的截断，不会越界哪怕 1 个字节
                    self.log(f"[*] 音频已被物理截断至 {safe_max_audio_size / (1024*1024):.2f} MB (已完美对齐整秒)。")
                    audio_size = safe_max_audio_size
                    with open(RAW_AUDIO_OUTPUT, "r+b") as f:
                        f.truncate(audio_size)
                # ====================================
                
                # === 【时间解耦与物理静音补齐】 ===
                # （接下来的代码都不用变，如果触发了截断，这里的 remainder 绝对等于 0，不会追加任何静音）
                display_seconds = audio_size // resample_hz
                remainder = audio_size % resample_hz
                if remainder != 0:
                    pad_size = resample_hz - remainder
                    with open(RAW_AUDIO_OUTPUT, "ab") as f:
                        f.write(b'\x80' * pad_size)  
                    audio_size += pad_size
                    self.log(f"[*] 音频尾部已自动填充 {pad_size} 字节静音 (完美对齐物理整秒)")
                # ====================================
                
                logic_seconds = audio_size // resample_hz
                logic_m = logic_seconds // 60
                logic_s = logic_seconds % 60
                # ====================================

                self.log("[*] [2/5] 渲染高精度中文 UI 与双轨制式详解字库...")
                ui_asm_data, digit_base, _, _, tiny_dict = self.generate_ui_data(display_seconds, is_dynamic)

                def get_string_asm(text):
                    asm = ""
                    for char in text:
                        idx = tiny_dict.get(char, tiny_dict[' '])
                        asm += f"    move.w  #${idx:04X}, $C00000\n"
                    return asm

                self.log(f"[*] [3/5] 装配双轨齿轮【混合无分支与 DDA 补偿】逻辑...")

                with open(active_asm_template, "r", encoding="utf-8") as f:
                    core_asm_text = f.read()

                ui_load_code = """
        move.l  #$40000000, $C00004
        lea     UITiles(pc), a0
        move.w  #(UITilesEnd - UITiles)/4 - 1, d7
    LoadTilesLoop:
        move.l  (a0)+, $C00000
        dbra    d7, LoadTilesLoop
        move.l  #$40000003, $C00004
        lea     UIMap(pc), a0
        move.w  #(UIMapEnd - UIMap)/2 - 1, d7
    LoadMapLoop:
        move.w  (a0)+, $C00000
        dbra    d7, LoadMapLoop
    """
                dispatcher_code = f"""
    PrintRegionInfo:
        move.b  $A10001, d0
        move.b  d0, d1
        andi.b  #$80, d1        
        bne.s   Check_Export_Print

    Check_JAP_Print:
        andi.b  #$40, d0        
        bne.w   Set_JAP_PAL_Print     
        bra.w   Set_JAP_NTSC_Print    

    Check_Export_Print:
        andi.b  #$40, d0        
        bne.w   Set_EU_PAL_Print      
        bra.w   Set_US_NTSC_Print     

    Set_JAP_NTSC_Print:
        move.l  #$4DB40003, $C00004
    {get_string_asm("JAP NTSC 60HZ")}
        rts

    Set_JAP_PAL_Print:
        move.l  #$4DB40003, $C00004
    {get_string_asm("JAP PAL 50HZ ")}
        rts

    Set_US_NTSC_Print:
        move.l  #$4DB40003, $C00004
    {get_string_asm("USA NTSC 60HZ")}
        rts

    Set_EU_PAL_Print:
        move.l  #$4DB40003, $C00004
    {get_string_asm("EU PAL 50HZ  ")}
        rts

    StartPlay:
        bsr.w   PrintRegionInfo
        move.b  $A10001, d0
        andi.b  #$40, d0
        bne.w   StartPlay_PAL
        bra.w   StartPlay_NTSC
    """
                if is_dynamic:
                    def gen_dynamic_loop(suffix, target_cycles, local_freq, is_pal=False, dda_frac=0):
                        jit_cyc = 18 if is_pal else 0
                        
                        pad_norm = target_cycles - (self.BASE_CYCLES_DYNAMIC + jit_cyc)
                        pad_s0   = target_cycles - (self.BASE_CYCLES_DYNAMIC + 46 + jit_cyc)
                        pad_vram = target_cycles - (self.BASE_CYCLES_DYNAMIC + 28 + jit_cyc)
                        pad_end  = target_cycles - (self.BASE_CYCLES_DYNAMIC + 16 + jit_cyc)
                        
                        def jitter(idx):
                            if not is_pal: return ""
                            return f"    add.w   #${dda_frac:04X}, d2\n    bcc.s   .NoJit_{suffix}_{idx}\n    nop\n.NoJit_{suffix}_{idx}:\n"
                        
                        init_d2 = "    move.w  #0, d2\n" if is_pal else ""
                        
                        return f"""
    StartPlay_{suffix}:
        move.b  #$2A, (a1)
        move.w  #{local_freq}, d4       
        move.w  #200, d3          
        move.w  #0, $FF0000
        move.w  #0, $FF0002
    {init_d2}
    PlayLoop_{suffix}:
        move.b  (a0)+, (a2)    
        subq.w  #1, d4
        beq.w   .TriggerOneSec_{suffix} 

    .NormCont_{suffix}:
    {jitter("N")}{self.get_pad_asm(pad_norm, f"WaitN_{suffix}")}
        subq.w  #1, d3
        bne.s   .SkipPoll_{suffix}
        move.w  #200, d3       
        move.b  (a4), d0       
        btst    #4, d0         
        bne.s   .SkipPause_{suffix}
        bsr.w   Pause                  
        bra.s   .SkipPoll_{suffix}     
    .SkipPause_{suffix}:
        btst    #5, d0         
        beq.w   Stop
    .SkipPoll_{suffix}:
        cmpa.l  #$100000, a0
        bne.w   PlayLoop_{suffix}
        bra.w   DoBankSwitch_{suffix}

    .TriggerOneSec_{suffix}:
        addq.w  #2, $FF0000       
        cmp.w   #120, $FF0000     
        bne.s   .SkipMin_{suffix} 
        move.w  #0, $FF0000       
        addq.w  #2, $FF0002       
        bra.s   .TimePad_{suffix} 
    .SkipMin_{suffix}:
        nop; nop; nop; nop; nop; nop; nop; nop; nop; nop
    .TimePad_{suffix}:
    {jitter(0)}{self.get_pad_asm(pad_s0, f"WaitS0_{suffix}")}

        move.b  (a0)+, (a2)
        move.l  #$48180003, $C00004
        move.w  $FF0002, d1
        lea     TensU(pc), a5
        move.w  (a5, d1.w), $C00000
    {jitter(1)}{self.get_pad_asm(pad_vram, f"WaitS1_{suffix}")}

        move.b  (a0)+, (a2)
        move.l  #$48980003, $C00004
        move.w  $FF0002, d1
        lea     TensL(pc), a5
        move.w  (a5, d1.w), $C00000
    {jitter(2)}{self.get_pad_asm(pad_vram, f"WaitS2_{suffix}")}

        move.b  (a0)+, (a2)
        move.l  #$481A0003, $C00004
        move.w  $FF0002, d1
        lea     UnitsU(pc), a5
        move.w  (a5, d1.w), $C00000
    {jitter(3)}{self.get_pad_asm(pad_vram, f"WaitS3_{suffix}")}

        move.b  (a0)+, (a2)
        move.l  #$489A0003, $C00004
        move.w  $FF0002, d1
        lea     UnitsL(pc), a5
        move.w  (a5, d1.w), $C00000
    {jitter(4)}{self.get_pad_asm(pad_vram, f"WaitS4_{suffix}")}

        move.b  (a0)+, (a2)
        move.l  #$481E0003, $C00004
        move.w  $FF0000, d1
        lea     TensU(pc), a5
        move.w  (a5, d1.w), $C00000
    {jitter(5)}{self.get_pad_asm(pad_vram, f"WaitS5_{suffix}")}

        move.b  (a0)+, (a2)
        move.l  #$489E0003, $C00004
        move.w  $FF0000, d1
        lea     TensL(pc), a5
        move.w  (a5, d1.w), $C00000
    {jitter(6)}{self.get_pad_asm(pad_vram, f"WaitS6_{suffix}")}

        move.b  (a0)+, (a2)
        move.l  #$48200003, $C00004
        move.w  $FF0000, d1
        lea     UnitsU(pc), a5
        move.w  (a5, d1.w), $C00000
    {jitter(7)}{self.get_pad_asm(pad_vram, f"WaitS7_{suffix}")}

        move.b  (a0)+, (a2)
        move.l  #$48A00003, $C00004
        move.w  $FF0000, d1
        lea     UnitsL(pc), a5
        move.w  (a5, d1.w), $C00000
    {jitter(8)}{self.get_pad_asm(pad_vram, f"WaitS8_{suffix}")}

        move.b  (a0)+, (a2)           
        move.w  #{local_freq}-9, d4   
        move.w  $FF0002, d1           
        cmp.w   #{logic_m * 2}, d1    
        bne.s   .NoLoop_{suffix}      
        move.w  $FF0000, d1           
        cmp.w   #{logic_s * 2}, d1   
        beq.w   LoopSong_{suffix}     
    .NoLoop_{suffix}:
    {jitter(9)}{self.get_pad_asm(pad_end, f"WaitS9_{suffix}")}
        cmpa.l  #$100000, a0          
        bne.w   PlayLoop_{suffix}     
        bra.w   DoBankSwitch_{suffix} 

    DoBankSwitch_{suffix}:
        addq.b  #1, d6          
        cmp.b   d5, d6          
        bls.s   ContinueSwitch_{suffix}  
        
    LoopSong_{suffix}:
        moveq   #1, d6          
        move.w  #0, $FF0000
        move.w  #0, $FF0002
        bsr.w   UpdateTimer             ; [新增] 强制调用底层的更新子程序，将屏幕立刻刷回 00:00
        move.b  d6, (a3)        
        move.l  #$080000, a0    
        bra.w   StartPlay_{suffix}      ; [修改] 不回 PlayLoop，而是跳到 StartPlay 重新初始化状态机
        
    ContinueSwitch_{suffix}:
        move.b  d6, (a3)        
        move.l  #$080000, a0    
        bra.w   PlayLoop_{suffix}       ; [保留] 普通的 512KB 切页依然直接回到 PlayLoop 维持循环紧凑
    """
                    loop_code = dispatcher_code + \
                                gen_dynamic_loop("NTSC", ntsc_actual_cycles, resample_hz, False, 0) + \
                                gen_dynamic_loop("PAL", pal_base_cycles, resample_hz, True, pal_dda_frac)
                else:
                    def gen_static_loop(suffix, target_cycles, is_pal=False, dda_frac=0):
                        base_overhead = self.BASE_CYCLES_STATIC + (18 if is_pal else 0)
                        pad_val = target_cycles - base_overhead
                        
                        jitter_code = f"    add.w   #${dda_frac:04X}, d2\n    bcc.s   .NoJit_{suffix}\n    nop\n.NoJit_{suffix}:\n" if is_pal else ""
                        init_d2 = "    move.w  #0, d2\n" if is_pal else ""

                        return f"""
    StartPlay_{suffix}:
        move.b  #$2A, (a1)
        move.l  #${audio_size:08X}, d4 
        move.w  #200, d3
    {init_d2}
    PlayLoop_{suffix}:
        move.b  (a0)+, (a2)
    {jitter_code}{self.get_pad_asm(pad_val, f"WaitM_{suffix}")}
        subq.l  #1, d4                 
        beq.w   StaticLoopRestart_{suffix}      
        subq.w  #1, d3
        bne.s   SkipPoll_{suffix}
        move.w  #200, d3
        move.b  (a4), d0
        btst    #4, d0
        bne.s   SkipPause_{suffix}
        bsr.w   Pause
        bra.s   SkipPoll_{suffix}
    SkipPause_{suffix}:
        btst    #5, d0
        beq.w   Stop
    SkipPoll_{suffix}:
        cmp.l   #$100000, a0
        bne.s   PlayLoop_{suffix}
        bra.w   DoBankSwitch_{suffix}

    DoBankSwitch_{suffix}:
        addq.b  #1, d6          
        cmp.b   d5, d6          
        bls.s   ContinueSwitch_{suffix}  
        moveq   #1, d6          
    ContinueSwitch_{suffix}:
        move.b  d6, (a3)        
        move.l  #$080000, a0    
        bra.w   PlayLoop_{suffix}

    StaticLoopRestart_{suffix}:                 
        moveq   #1, d6                 
        move.b  d6, (a3)               
        move.l  #$080000, a0           
        bra.w   StartPlay_{suffix}       
    """
                    loop_code = dispatcher_code + \
                                gen_static_loop("NTSC", ntsc_actual_cycles, False, 0) + \
                                gen_static_loop("PAL", pal_base_cycles, True, pal_dda_frac)

                final_asm = core_asm_text.replace("; {PYTHON_INJECT_UI_LOAD}", ui_load_code)
                final_asm = final_asm.replace("; {PYTHON_INJECT_PLAYLOOP}", loop_code)
                final_asm = final_asm.replace("{DIGIT_BASE}", str(digit_base))
                final_asm = final_asm.replace("; {PYTHON_INJECT_UI_DATA}", ui_asm_data)

                with open(ASM_TEMP_SOURCE, "w", encoding="utf-8") as f:
                    f.write(final_asm)

                self.log(f"[*] [4/5] 编译底层环境核心...")
                asm_cmd = [ASM_COMPILER, "/p", "/o", "ae-", ASM_TEMP_SOURCE, f",{ASM_OUTPUT}"]
                asm_result = subprocess.run(asm_cmd, capture_output=True, text=True, errors="replace", creationflags=CREATE_NO_WINDOW)
                if not os.path.exists(ASM_OUTPUT) or asm_result.returncode != 0: raise Exception(f"编译失败: {asm_result.stdout}")

                self.log("[*] [5/5] 组装 .bin ROM 并修正 Header...")
                with open(ASM_OUTPUT, "rb") as f: core_data = bytearray(f.read())
                core_data.extend(b'\xFF' * (BANK_SIZE - len(core_data)))
                with open(RAW_AUDIO_OUTPUT, "rb") as f: audio_data = bytearray(f.read(audio_size)) 
                remainder = len(audio_data) % BANK_SIZE
                if remainder != 0: audio_data.extend(b'\x80' * (BANK_SIZE - remainder))
                
                full_rom = core_data + audio_data
                full_rom[0x01A4:0x01A8] = struct.pack(">I", len(full_rom) - 1)
                full_rom[0x01C0] = (len(full_rom) // BANK_SIZE) - 1
                full_rom = self.fix_checksum(full_rom)

                with open(rom_out, "wb") as f: f.write(full_rom)
                self.log(f"\n[✔] 完美构建成功！已自动输出至根目录：\n{os.path.basename(rom_out)}")
            except Exception as e: 
                self.log(f"[✘] 错误: {e}")
            finally:
                self.build_btn.config(state=tk.NORMAL, text="⚡ 智 能 编 译 ROM")
                if self.cleanup_var.get():
                    for tmp_file in [ASM_TEMP_SOURCE, ASM_OUTPUT, RAW_AUDIO_OUTPUT]:
                        if os.path.exists(tmp_file):
                            try: os.remove(tmp_file)
                            except: pass

    def fix_checksum(self, rom_data):
        if len(rom_data) < 512: return rom_data
        checksum = 0
        for i in range(0x200, len(rom_data), 2):
            if i + 1 < len(rom_data): checksum = (checksum + struct.unpack_from(">H", rom_data, i)[0]) & 0xFFFF
        rom_data[0x18E:0x190] = struct.pack(">H", checksum)
        return rom_data


if __name__ == "__main__":
    app = MDAudioBuilder()
    app.mainloop()