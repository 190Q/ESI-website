(function () {
  'use strict';

  var background = new Image();
  var backgroundReady = new Promise(function (resolve, reject) {
    background.onload = resolve;
    background.onerror = reject;
    background.src = '/images/questboard.png';
  });
  var fontStylesReady = new Promise(function (resolve) {
    var link = document.querySelector('link[href="/css/fonts/minecraft.css"]');
    if (link && link.sheet) {
      resolve();
      return;
    }
    if (!link) {
      link = document.createElement('link');
      link.rel = 'stylesheet';
      link.href = '/css/fonts/minecraft.css';
      link.setAttribute('data-built-in-font-css', 'minecraft');
    }
    link.addEventListener('load', resolve, { once: true });
    link.addEventListener('error', resolve, { once: true });
    if (!link.parentNode) document.head.appendChild(link);
  });

  function rewardParts(quest, choice) {
    var ep = Number(quest.base_ep || 0);
    var le = Number(quest.le_amount || 0);
    if (choice === 'all_ep') {
      ep = quest.all_ep_total != null ? Number(quest.all_ep_total) : ep + Number(quest.converted_ep || 0);
      le = 0;
    }
    var parts = [];
    if (ep > 0) parts.push({ text: ep.toLocaleString('en-GB') + ' EP', colour: 'ep' });
    if (le > 0) parts.push({ text: le.toLocaleString('en-GB') + ' LE', colour: 'le' });
    return parts;
  }

  function rewardText(quest, choice) {
    var parts = rewardParts(quest, choice);
    return parts.length ? parts.map(function (part) { return part.text; }).join(' + ') : 'No rewards';
  }

  function wrapText(ctx, text, width) {
    var lines = [];
    String(text || '').replace(/\r/g, '').split('\n').forEach(function (paragraph) {
      var line = '';
      paragraph.split(/\s+/).filter(Boolean).forEach(function (word) {
        var candidate = line ? line + ' ' + word : word;
        if (ctx.measureText(candidate).width <= width) {
          line = candidate;
          return;
        }
        if (line) lines.push(line);
        line = '';
        Array.from(word).forEach(function (character) {
          if (line && ctx.measureText(line + character).width > width) {
            lines.push(line);
            line = '';
          }
          line += character;
        });
      });
      lines.push(line);
    });
    return lines;
  }

  function drawBlock(ctx, text, rect, maxSize, font, colour, bold, align) {
    if (!text) return;
    var size = maxSize;
    var lines;
    var lineHeight;
    while (true) {
      ctx.font = (bold ? 'bold ' : '') + size + 'px ' + font;
      lines = wrapText(ctx, text, rect.width);
      lineHeight = size * 1.12;
      if (lines.length * lineHeight <= rect.height || size <= 1) break;
      size -= 1;
    }
    ctx.save();
    ctx.beginPath();
    ctx.rect(rect.x, rect.y, rect.width, rect.height);
    ctx.clip();
    var scale = Math.min(1, rect.height / (lines.length * lineHeight));
    ctx.translate(rect.x, rect.y);
    ctx.scale(1, scale);
    ctx.fillStyle = colour;
    ctx.textBaseline = 'top';
    ctx.textAlign = align || 'left';
    var x = align === 'center' ? rect.width / 2 : 0;
    var y = Math.max(0, (rect.height / scale - lines.length * lineHeight) / 2);
    lines.forEach(function (line, index) {
      ctx.fillText(line, x, y + index * lineHeight, rect.width);
    });
    ctx.restore();
  }

  function drawReward(ctx, quest, font, colours) {
    var rewards = rewardParts(quest);
    var parts = [];
    rewards.forEach(function (reward, index) {
      if (index) parts.push({ text: ' & ', colour: colours.text });
      parts.push({ text: reward.text, colour: colours[reward.colour] });
    });
    if (!parts.length) parts.push({ text: 'No rewards', colour: colours.text });
    var size = 27;
    var width;
    do {
      ctx.font = size + 'px ' + font;
      width = parts.reduce(function (total, part) { return total + ctx.measureText(part.text).width; }, 0);
      if (width <= 340) break;
      size -= 1;
    } while (size > 1);
    var x = 350 - width / 2;
    ctx.save();
    ctx.beginPath();
    ctx.rect(180, 352, 340, 38);
    ctx.clip();
    ctx.textAlign = 'left';
    ctx.textBaseline = 'top';
    parts.forEach(function (part) {
      ctx.fillStyle = part.colour;
      ctx.fillText(part.text, x, 354);
      x += ctx.measureText(part.text).width;
    });
    ctx.restore();
  }

  function render(canvas, quest) {
    if (!canvas) return;
    canvas._questArtData = Object.assign({}, quest);
    var version = (canvas._questArtVersion || 0) + 1;
    canvas._questArtVersion = version;
    var style = getComputedStyle(canvas);
    var heading = "'Monocraft', monospace";
    var body = heading;
    var colours = {
      text: style.getPropertyValue('--green-deep').trim() || style.color,
      ep: style.getPropertyValue('--blue').trim() || style.color,
      le: style.getPropertyValue('--online').trim() || style.color,
    };
    var fontsReady = fontStylesReady.then(function () {
      return document.fonts
        ? Promise.all([document.fonts.load('bold 36px ' + heading), document.fonts.load('18px ' + body)])
        : null;
    }).catch(function () {});
    Promise.all([backgroundReady, fontsReady]).then(function () {
      if (canvas._questArtVersion !== version) return;
      canvas.width = 700;
      canvas.height = 637;
      var ctx = canvas.getContext('2d');
      ctx.drawImage(background, 0, 0, canvas.width, canvas.height);
      drawBlock(ctx, quest.title || 'Quest title', { x: 180, y: 105, width: 340, height: 42 }, 36, heading, colours.text, true, 'center');
      drawBlock(ctx, 'Requirement:', { x: 180, y: 158, width: 340, height: 24 }, 19, heading, colours.text, true);
      drawBlock(ctx, quest.description || 'Quest requirement', { x: 190, y: 183, width: 320, height: 76 }, 18, body, colours.text, false, 'center');
      drawBlock(ctx, quest.metric_key ? 'Progress tracked automatically' : 'Submit proof of completion\non the quest board',
        { x: 190, y: 270, width: 320, height: 44 }, 18, body, colours.text, false, 'center');
      drawBlock(ctx, 'Reward:', { x: 180, y: 327, width: 340, height: 24 }, 19, heading, colours.text, true);
      drawReward(ctx, quest, body, colours);
    }).catch(function () {
      canvas.setAttribute('aria-label', 'Quest board image unavailable');
    });
  }

  function redraw() {
    document.querySelectorAll('canvas[data-quest-art]').forEach(function (canvas) {
      if (canvas._questArtData) render(canvas, canvas._questArtData);
    });
  }

  window.addEventListener('themechange', redraw);
  if (document.fonts && document.fonts.addEventListener) document.fonts.addEventListener('loadingdone', redraw);
  new MutationObserver(redraw).observe(document.documentElement, {
    attributes: true,
    attributeFilter: ['data-theme', 'data-font'],
  });
  new MutationObserver(function (mutations) {
    if (mutations.some(function (mutation) {
      return Array.from(mutation.addedNodes).concat(Array.from(mutation.removedNodes)).some(function (node) {
        return node.id === 'esi-custom-font-style' || node.id === 'esi-custom-theme-style';
      }) || (mutation.target.id === 'esi-custom-font-style' || mutation.target.id === 'esi-custom-theme-style');
    })) redraw();
  }).observe(document.head, { childList: true, subtree: true, characterData: true });
  window.QuestArt = Object.freeze({ render: render, rewardParts: rewardParts, rewardText: rewardText });
}());
