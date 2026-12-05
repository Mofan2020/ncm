/* 晋江阅读器：正文渲染和排版。
 *
 * 这一份代码被两个地方用：主窗口里的内嵌阅读器，和单独开一个窗口的
 * 阅读器（jjwxc-reader.html）。所以它只管「把正文画出来」，不负责
 * 取数据——取数据的地方不一样（主窗口用 state.api，独立窗口用
 * window.pywebview.api）。
 *
 * 排版这几项都是用户自己定的：字号、背景、行距、字体。设置从
 * settings.jjwxc 来，落到容器上的 CSS 变量上。
 */
'use strict';

(function () {
    /** 背景主题：名字 -> 颜色。 */
    const BACKGROUNDS = {
        light: { bg: '#f7f5f0', fg: '#2b2b2b', muted: '#8a8378' },
        dark: { bg: '#1c1c1e', fg: '#d8d5cd', muted: '#8b8880' },
        sepia: { bg: '#f2e8d5', fg: '#4a3f30', muted: '#9a8a72' },
        green: { bg: '#e4efe1', fg: '#2f3d2c', muted: '#7d8f79' },
        paper: { bg: '#ffffff', fg: '#1f1f1f', muted: '#8a8a8a' }
    };

    /** 正文里的段落：一行算一段，空行是段落的分界。 */
    function splitParagraphs(text) {
        return String(text || '')
            .replace(/\r\n/g, '\n')
            .split(/\n{2,}/)
            .map((line) => line.replace(/\n/g, ' ').trim())
            .filter((line) => line.length > 0);
    }

    /**
     * 把排版设置落到容器上。
     *
     * 用 CSS 变量而不是逐个元素设样式：正文里的元素多，走变量一次
     * 就够，字号和行距也不会因为漏了某个节点而对不上。
     */
    function applySettings(container, settings) {
        if (!container) return;
        const opts = settings || {};
        const size = Number(opts.reader_font_size) || 18;
        const lineHeight = Number(opts.reader_line_height) || 1.9;
        const family = String(opts.reader_font_family || '').trim();
        container.style.setProperty('--jjwxc-font-size', size + 'px');
        container.style.setProperty('--jjwxc-line-height', String(lineHeight));
        if (family) {
            container.style.setProperty('--jjwxc-font-family', family);
        } else {
            container.style.removeProperty('--jjwxc-font-family');
        }
        const theme = String(opts.reader_background || 'system').toLowerCase();
        const colors = BACKGROUNDS[theme];
        if (colors) {
            container.style.setProperty('--jjwxc-bg', colors.bg);
            container.style.setProperty('--jjwxc-fg', colors.fg);
            container.style.setProperty('--jjwxc-muted', colors.muted);
            container.dataset.jjwxcBackground = theme;
        } else {
            // 「跟随应用」：颜色交给 CSS 里的浅色/深色规则定。**标记要留着**：
            // 那条深色规则的选择器是 [data-jjwxc-background="system"]，把属性
            // 删掉的话它永远匹配不上，深色下阅读器是白的。
            container.dataset.jjwxcBackground = 'system';
            container.style.removeProperty('--jjwxc-bg');
            container.style.removeProperty('--jjwxc-fg');
            container.style.removeProperty('--jjwxc-muted');
        }
    }

    /**
     * 画一章正文。
     *
     * payload: {title, chapter_title, content, chapter_id, novel_id,
     *           index, total, is_vip, error}
     */
    function render(container, payload, options) {
        if (!container) return;
        const opts = options || {};
        const data = payload || {};
        container.innerHTML = '';

        const body = document.createElement('div');
        body.className = 'jjwxc-reader-body';

        if (data.error) {
            const note = document.createElement('p');
            note.className = 'jjwxc-reader-note is-error';
            note.textContent = data.error;
            body.appendChild(note);
        } else if (data.is_vip) {
            // VIP 章节不登录拿不到正文：说清楚，别给空白页。
            const note = document.createElement('p');
            note.className = 'jjwxc-reader-note is-vip';
            note.textContent = opts.vipText
                || '这一章是 VIP 章节，不登录账号看不到内容。';
            body.appendChild(note);
        } else {
            const paragraphs = splitParagraphs(data.content);
            if (!paragraphs.length) {
                const note = document.createElement('p');
                note.className = 'jjwxc-reader-note';
                note.textContent = opts.emptyText || '这一章没有内容。';
                body.appendChild(note);
            } else {
                paragraphs.forEach((line) => {
                    const para = document.createElement('p');
                    para.className = 'jjwxc-reader-paragraph';
                    para.textContent = line;
                    body.appendChild(para);
                });
            }
        }
        container.appendChild(body);
    }

    /**
     * 读到哪里了（0..1）。用来存进度。
     *
     * 算的是「正文读过的比例」，不是整页比例：上面那堆工具栏不算，
     * 否则刚开始读就显示 100%。
     */
    function readPercent(container) {
        if (!container) return 0;
        const scroller = container.querySelector('[data-jjwxc-scroller]')
            || container.parentElement || container;
        const total = scroller.scrollHeight - scroller.clientHeight;
        if (total <= 0) return 1;
        const done = scroller.scrollTop;
        return Math.min(1, Math.max(0, done / total));
    }

    /** 滚到某个比例（恢复进度用）。 */
    function scrollToPercent(container, percent) {
        if (!container) return;
        const scroller = container.querySelector('[data-jjwxc-scroller]')
            || container.parentElement || container;
        const total = scroller.scrollHeight - scroller.clientHeight;
        if (total <= 0) return;
        scroller.scrollTop = total * Math.min(1, Math.max(0, percent || 0));
    }

    window.JjwxcReader = {
        BACKGROUNDS: BACKGROUNDS,
        applySettings: applySettings,
        render: render,
        readPercent: readPercent,
        scrollToPercent: scrollToPercent,
        splitParagraphs: splitParagraphs
    };
})();
