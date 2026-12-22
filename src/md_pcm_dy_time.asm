; ==============================================================================
; MD PCM 引擎核心 (内置中文 UI + 动态走秒 + 手柄控制 + 经典蓝底) - 极速净版
; ==============================================================================

    org $000000
    dc.l $00FFFE00          
    dc.l EntryPoint         
    
    org $000100             
    dc.b "SEGA SSF        "  ; System Type: 必须是 SEGA SSF，这是触发 BlastEm 和烧录卡开启大容量 Mapper 的底层暗号
    dc.b "YMLKING 20260622"  ; Copyright: 填你的名字或日期，占位 16 字节即可
    dc.b "SEGA SSF2 AUDIO PLAYER DYNAMIC TIME             " 
    dc.b "SEGA SSF2 AUDIO PLAYER DYNAMIC TIME             " 
    dc.b "GM 00000000-00"   
    dc.w $0000              
    dc.b "J               " 
    dc.l $00000000, $000FFFFF 
    dc.l $00FF0000, $00FFFFFF 
    dc.b "            "     

    org $0001C0
MaxBankStorage:
    dc.b $00

    org $0001F0
    dc.b "JUE             "

EntryPoint:
    move.w  #$2700, sr

    move.b  $A10001, d0
    andi.b  #$0F, d0
    beq.s   SkipTMSS
    move.l  #$53454741, $A14000 
SkipTMSS:

    move.w  #$0100, $A11100 
    move.w  #$0100, $A11200 
WaitZ80:
    btst    #0, $A11100     
    bne.s   WaitZ80

    lea     $C00004, a4
    lea     VDPInitData(pc), a5
    moveq   #18, d7
InitVDPLoop:
    move.w  (a5)+, (a4)
    dbra    d7, InitVDPLoop

    move.l  #$40000000, (a4)
    move.w  #$7FFF, d7      
ClearVRAM:
    move.w  #0, $C00000
    dbra    d7, ClearVRAM

    ; 【核心色彩设定】加载 4 组调色板
    move.l  #$C0000000, (a4)    
    move.w  #$0E82, $C00000     ; 0号调色板 0号色 (天空蓝背景)
    
    move.l  #$C01E0000, (a4)    ; Pal 0, Col 15 -> 默认 (白色)
    move.w  #$0EEE, $C00000     
    move.l  #$C03E0000, (a4)    ; Pal 1, Col 15 -> 播放 (绿色)
    move.w  #$00E0, $C00000     
    move.l  #$C05E0000, (a4)    ; Pal 2, Col 15 -> 暂停 (黄色)
    move.w  #$00EE, $C00000     
    move.l  #$C07E0000, (a4)    ; Pal 3, Col 15 -> 停止 (红色)
    move.w  #$000E, $C00000     

    ; --- 注入点：加载字库与界面 ---
    ; {PYTHON_INJECT_UI_LOAD}

    move.w  #$8144, (a4)    
    move.b  #0, $A130F1     
    move.b  #1, $A130F3     
    move.b  #$40, $A10009       
    
    move.b  #$2B, $A04000
    nop; nop
    move.b  #$80, $A04001
    move.b  #$B6, $A04002
    nop; nop
    move.b  #$C0, $A04003

    moveq   #0, d5
    move.b  MaxBankStorage, d5

    lea     $A04000, a1     
    lea     $A04001, a2     
    lea     $A130F3, a3     
    lea     $A10003, a4     
    move.l  #$080000, a0    
    moveq   #1, d6              

    bsr.w   PrintRegionInfo 
    bra.w   Stop            

; ==============================================================================
; {PYTHON_INJECT_PLAYLOOP}
; ==============================================================================

; ======================= 独立暂停逻辑 =======================
Pause:
    bsr.w   SetStatePause
    move.b  #$2A, (a1)
    nop; nop
    move.b  #$80, (a2)      
WaitBUp_Pause:
    move.b  (a4), d0
    btst    #4, d0          
    beq.s   WaitBUp_Pause

WaitResume_Pause:
    move.b  #$00, (a4)      
    nop; nop
    move.b  (a4), d0
    btst    #4, d0          
    beq.s   WaitAUp_Pause
    
    move.b  #$40, (a4)      
    nop; nop
    move.b  (a4), d0
    btst    #5, d0          
    bne.s   WaitResume_Pause

    ; 如果在暂停时按下了 Stop 键
    addq.l  #4, sp          ; 清理 Pause 时压入堆栈的返回地址
    bra.w   Stop

WaitAUp_Pause:
    move.b  (a4), d0
    btst    #4, d0
    beq.s   WaitAUp_Pause
    bsr.w   SetStatePlay
    move.b  #$40, (a4)      
    
    ; === 核心修改区：跨制式热切换与安全降落 ===
    addq.l  #4, sp          ; 丢弃原先 bsr.w Pause 压入的旧返回地址
    
    bsr.w   PrintRegionInfo ; 强行刷新 UI 文本为当前最新制式
    
    ; 安全边界检查 (替代原先在 PlayLoop 里的 .SkipPoll 检测)
    ; 防止刚好在 512KB 边界暂停时，跳回直接读取导致的越界崩溃
    cmpa.l  #$100000, a0
    beq.s   .HotSwapBank    
    
.HotSwapNormal:
    move.b  $A10001, d0
    andi.b  #$40, d0
    bne.s   .GoPAL
    bra.w   PlayLoop_NTSC   ; 直接强行着陆到 NTSC 循环
.GoPAL:
    bra.w   PlayLoop_PAL    ; 直接强行着陆到 PAL 循环
    
.HotSwapBank:
    move.b  $A10001, d0
    andi.b  #$40, d0
    bne.s   .BankPAL
    bra.w   DoBankSwitch_NTSC ; 刚好卡在切页瞬间着陆
.BankPAL:
    bra.w   DoBankSwitch_PAL

; ======================= 独立停止逻辑 =======================
Stop:
    bsr.w   SetStateStop
    move.b  #$2A, (a1)
    nop; nop
    move.b  #$80, (a2)  
    clr.l   $FF0000         
    bsr.w   UpdateTimer
    moveq   #1, d6          
    move.b  d6, (a3)        
    move.l  #$080000, a0    
WaitCUp_Stop:
    move.b  #$40, (a4)
    nop; nop
    move.b  (a4), d0
    btst    #5, d0          
    beq.s   WaitCUp_Stop

WaitResume_Stop:
    move.b  #$00, (a4)      
    nop; nop
    move.b  (a4), d0
    btst    #4, d0          
    beq.s   WaitAUp_Stop
    bra.s   WaitResume_Stop

WaitAUp_Stop:
    move.b  (a4), d0
    btst    #4, d0
    beq.s   WaitAUp_Stop
    bsr.w   SetStatePlay
    move.b  #$40, (a4)      
    bra.w   StartPlay       ; 停止恢复必须从头初始化

UpdateTimer:
    movem.l d0-d3/a4-a5, -(sp)
    lea     $C00004, a5
    lea     $C00000, a4
    
    move.w  $FF0002, d0
    bsr.w   Div10  
    move.w  d1, d2 
    move.l  #$48180003, (a5) 
    bsr.w   DrawDigitUpper
    move.l  #$48980003, (a5) 
    bsr.w   DrawDigitLower
    
    move.w  d0, d2
    move.l  #$481A0003, (a5) 
    bsr.w   DrawDigitUpper
    move.l  #$489A0003, (a5) 
    bsr.w   DrawDigitLower
    
    ; 【优化】彻底去除了强行绘制冒号 ":" 的冗余逻辑，因为界面生成时已包含静态冒号
    
    move.w  $FF0000, d0
    bsr.w   Div10
    move.w  d1, d2
    move.l  #$481E0003, (a5) 
    bsr.w   DrawDigitUpper
    move.l  #$489E0003, (a5) 
    bsr.w   DrawDigitLower
    
    move.w  d0, d2
    move.l  #$48200003, (a5) 
    bsr.w   DrawDigitUpper
    move.l  #$48A00003, (a5) 
    bsr.w   DrawDigitLower
    
    movem.l (sp)+, d0-d3/a4-a5
    rts

Div10:
    moveq   #0, d1
.loop:
    cmp.w   #10, d0
    blt.s   .done
    sub.w   #10, d0
    addq.w  #1, d1
    bra.s   .loop
.done:
    rts

DrawDigitUpper:
    move.w  d2, d3
    lsl.w   #1, d3
    add.w   #{DIGIT_BASE}, d3
    move.w  d3, (a4)
    rts

DrawDigitLower:
    ; 【优化】直接复用 DrawDigitUpper 算好的 d3，不再去白做 lsl.w 和 add.w 乘法偏移
    addq.w  #1, d3
    move.w  d3, (a4)
    rts

VDPInitData:
    dc.w $8004, $8114, $8230, $833C, $8407, $857C, $8600, $8700, $8800, $8900
    dc.w $8A00, $8B00, $8C81, $8D3F, $8E00, $8F02, $9001, $9100, $9200

; ==============================================================================
; 动态按钮颜色高亮状态机 (VRAM 劫持引擎 - 清理双重覆写)
; ==============================================================================
SetStatePlay:
    movem.l d0-d7/a0-a1, -(sp)
    move.w  #$4000, d3      ; 播放高亮
    moveq   #0, d4          ; 其他熄灭
    moveq   #0, d5          
    bra.s   ApplyStates

SetStatePause:
    movem.l d0-d7/a0-a1, -(sp)
    moveq   #0, d3
    move.w  #$4000, d4      ; 暂停高亮
    moveq   #0, d5
    bra.s   ApplyStates

SetStateStop:
    movem.l d0-d7/a0-a1, -(sp)
    moveq   #0, d3
    moveq   #0, d4
    move.w  #$4000, d5      ; 停止高亮

ApplyStates:
    ; 【优化】整合写入状态，抹除了原先无脑 ResetAllButtons 导致的重复覆盖渲染
    lea     UIMap+3074(pc), a1
    move.l  #$4C020003, d1
    move.w  d3, d2
    bsr.w   DrawButtonColors
    
    lea     UIMap+3100(pc), a1
    move.l  #$4C1C0003, d1
    move.w  d4, d2
    bsr.w   DrawButtonColors
    
    lea     UIMap+3126(pc), a1
    move.l  #$4C360003, d1
    move.w  d5, d2
    bsr.w   DrawButtonColors
    
    movem.l (sp)+, d0-d7/a0-a1
    rts

DrawButtonColors:
    moveq   #2, d6                ; 循环 3 行 (覆盖 Y 轴 24 像素，包裹字体上下溢出)
.row_loop:
    move.l  d1, $C00004           ; 设定当前行 VRAM 地址
    moveq   #13, d7               ; 循环 14 列 (覆盖 X 轴 112 像素，包容所有字符宽度)
.col_loop:
    move.w  (a1)+, d0
    andi.w  #$9FFF, d0            ; 擦除旧调色板位
    or.w    d2, d0                ; 注入新调色板位
    move.w  d0, $C00000
    dbra    d7, .col_loop
    
    adda.l  #100, a1              ; 128字节/行 - 28字节 = 100字节，精确对齐下一行 UIMap
    add.l   #$00800000, d1        ; VRAM 地址下移一行 ($80 字节)
    dbra    d6, .row_loop
    rts

; ==============================================================================
; {PYTHON_INJECT_UI_DATA}