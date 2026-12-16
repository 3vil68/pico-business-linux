# SPDX-License-Identifier: AGPL-3.0-or-later
"""Dashboard permission page. The two hit targets share their layout with the broker."""
from math import pi
from language import tr

def buttons(mouse):
    if mouse:
        return (("control", .105, .52, tr("Mouse control")), ("view", .545, .895, tr("View only")))
    return (("view", .25, .75, tr("Show desktop")),)

def choose(x, y, mouse):
    if .38 <= y <= .62:
        for action,left,right,_ in buttons(mouse):
            if left <= x <= right:
                return action
    return None

def consent(name, w, h, mouse=False):
    import cairo
    image = cairo.ImageSurface(cairo.FORMAT_ARGB32, w, h)
    c = cairo.Context(image)
    def rgb(value):
        c.set_source_rgb(*(int(value[i:i+2],16)/255 for i in (0,2,4)))
    def caption(text, y, size, color, bold=False, x=.5, span=.89):
        c.select_font_face("Noto Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_BOLD if bold else cairo.FONT_WEIGHT_NORMAL)
        c.set_font_size(size)
        x0,y0,width,height,*_ = c.text_extents(text)
        if width > span*w:
            c.set_font_size(size * (span*w/width))
            x0,y0,width,height,*_ = c.text_extents(text)
        c.move_to(w*x-width/2-x0,h*y-height/2-y0)
        rgb(color)
        c.show_text(text)
    m=min(w/1.76,h)
    rgb('1f1f1f')
    c.paint()
    rgb('141414')
    c.rectangle(0,0,w,h*.13)
    c.fill()
    caption(tr("PICO    |    Business Streaming for Linux"), .065, m*.035, 'c9c9c9')
    caption(tr("Open desktop  ·  {0}").format(name[:25]), .214, m*.066, 'eeeeee', True)
    caption(tr("The entire screen stays visible until you leave this tab."), .303, m*.036, 'bcbcbc')
    for action,left,right,title in buttons(mouse):
        x1,x2,y1,y2,r=w*left,w*right,h*.38,h*.62,m*.028
        c.new_path()
        for i,(a,b) in enumerate(((x2-r,y1+r),(x2-r,y2-r),(x1+r,y2-r),(x1+r,y1+r))):
            c.arc(a,b,r,(i-1)*pi/2,i*pi/2)
        c.close_path()
        main=action=="control" or not mouse
        rgb('3d8bff' if main else '393939')
        c.fill()
        caption(title,.5,m*.065,'ffffff' if main else 'e6e6e6',True,(left+right)/2,right-left-.044)
    caption(tr("Select with the trigger or hold both thumbsticks for 2 seconds to view only."), .71, m*.038, 'cccccc')
    if mouse:
        caption(tr("With mouse control, point to move the cursor and press the trigger to click."),.797,m*.041,'eeeeee',True)
    else:
        caption(tr("Mouse control is unavailable on this monitor."),.797,m*.039,'eeeeee',True)
    caption(tr("To zoom, point at the text and hold both thumbsticks for 2 seconds."), .903, m*.04, '80b6ff', True)
    caption("Source  ·  github.com/3vil68/pico-business-linux  ·  AGPL-3.0-or-later", .969, m*.023, 'bcbcbc')
    image.flush()
    pixels=bytearray(image.get_data())
    pixels[0::4],pixels[2::4]=pixels[2::4],pixels[0::4]
    return pixels
