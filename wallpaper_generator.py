"""
Wallpaper generator for per-device customized wallpapers.
Generates images with device details overlaid for easy identification.
"""

import base64
import io
import os
from datetime import datetime

try:
    from PIL import Image, ImageDraw, ImageFont
    PILLOW_AVAILABLE = True
except ImportError:
    PILLOW_AVAILABLE = False
    print("[WARN] Pillow not installed - wallpaper generation disabled")

try:
    import barcode
    from barcode.writer import ImageWriter
    BARCODE_AVAILABLE = True
    print("[INFO] python-barcode loaded successfully")
except ImportError as e:
    BARCODE_AVAILABLE = False
    print(f"[WARN] python-barcode not installed - barcode generation disabled: {e}")

# Default template path - if this file exists, it's used as background
DEFAULT_TEMPLATE_PATH = '/data/wallpaper_template.png'


# Default wallpaper settings
DEFAULT_WIDTH = 2048
DEFAULT_HEIGHT = 2732  # iPad Pro 12.9" resolution
DEFAULT_BG_COLOR = (30, 41, 59)  # Slate-800
DEFAULT_TEXT_COLOR = (255, 255, 255)
DEFAULT_ACCENT_COLOR = (59, 130, 246)  # Blue-500


def is_available():
    """Check if wallpaper generation is available."""
    return PILLOW_AVAILABLE


def generate_barcode_image(data: str, target_width: int = 400, target_height: int = 80) -> Image.Image:
    """
    Generate a Code128 barcode image optimized for scanning.

    Generates at high resolution then scales to exact target dimensions
    using NEAREST neighbor to preserve sharp edges. Adds a white text box
    with the barcode value overlaid at the bottom.

    Args:
        data: The data to encode in the barcode
        target_width: Exact target width in pixels
        target_height: Exact target height in pixels

    Returns:
        PIL Image of the barcode at exact target dimensions, or None if unavailable
    """
    if not BARCODE_AVAILABLE:
        return None

    try:
        # Create Code128 barcode
        Code128 = barcode.get_barcode_class('code128')

        # Custom writer for scannable barcodes
        writer = ImageWriter()

        # Generate at high resolution WITHOUT text - we'll add our own
        code = Code128(data, writer=writer)
        buffer = io.BytesIO()
        code.write(buffer, options={
            'module_width': 0.6,           # Thick bars for good scanning
            'module_height': 20,           # Tall bars
            'font_size': 0,                # No built-in text
            'text_distance': 0,            # No text spacing
            'quiet_zone': 6.5,             # Standard quiet zone for scanner detection
            'write_text': False,           # Disable built-in text
            'dpi': 300,                    # High DPI for sharp output
        })
        buffer.seek(0)

        # Open the generated barcode
        barcode_img = Image.open(buffer)

        # Scale to EXACT target dimensions using NEAREST neighbor
        # NEAREST preserves sharp black/white edges critical for scanning
        barcode_img = barcode_img.resize((target_width, target_height), Image.Resampling.NEAREST)

        # Convert to RGBA
        if barcode_img.mode != 'RGBA':
            barcode_img = barcode_img.convert('RGBA')

        # Now add our own text with white background box
        draw = ImageDraw.Draw(barcode_img)

        # Try to load a monospace font for the barcode text
        text_font = None
        font_size = max(14, target_height // 6)  # Scale font with barcode size
        font_paths = [
            '/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf',
            '/usr/share/fonts/TTF/DejaVuSansMono-Bold.ttf',
            '/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf',
            '/usr/share/fonts/truetype/freefont/FreeMono.ttf',
        ]
        for font_path in font_paths:
            try:
                text_font = ImageFont.truetype(font_path, font_size)
                break
            except (OSError, IOError):
                continue

        if not text_font:
            text_font = ImageFont.load_default()

        # Measure text
        text_bbox = draw.textbbox((0, 0), data, font=text_font)
        text_width = text_bbox[2] - text_bbox[0]
        text_height = text_bbox[3] - text_bbox[1]

        # White box dimensions - tight around text with small padding
        box_padding_x = 6
        box_padding_y = 2
        box_width = text_width + (box_padding_x * 2)
        box_height = text_height + (box_padding_y * 2)

        # Position: centered horizontally, raised to align with quiet zone
        # quiet_zone is 6.5mm at 300dpi, scaled proportionally to target
        bottom_margin = max(4, target_height // 15)  # Proportional to barcode height
        box_x = (target_width - box_width) // 2
        box_y = target_height - box_height - bottom_margin

        # Draw white rectangle
        draw.rectangle(
            [(box_x, box_y), (box_x + box_width, box_y + box_height)],
            fill=(255, 255, 255, 255)
        )

        # Draw text centered in the box
        text_x = box_x + box_padding_x
        text_y = box_y + box_padding_y
        draw.text((text_x, text_y), data, font=text_font, fill=(0, 0, 0, 255))

        print(f"[WALLPAPER] Generated barcode for '{data}': {target_width}x{target_height}px (with text box)")
        return barcode_img

    except Exception as e:
        print(f"[WALLPAPER] Barcode generation failed: {e}")
        return None


def generate_device_wallpaper(
    device_label: str,
    serial_number: str,
    trolley: str,
    libcode: str = None,
    device_number: int = None,
    width: int = DEFAULT_WIDTH,
    height: int = DEFAULT_HEIGHT,
    bg_color: tuple = DEFAULT_BG_COLOR,
    text_color: tuple = DEFAULT_TEXT_COLOR,
    accent_color: tuple = DEFAULT_ACCENT_COLOR,
    show_serial: bool = True,
    show_trolley: bool = True,
    show_libcode: bool = True,
    show_barcodes: bool = True,
    template_path: str = None
) -> str:
    """
    Generate a wallpaper image with device details.

    Args:
        device_label: Device display name (e.g., "Red 01")
        serial_number: Device serial number
        trolley: Trolley name (e.g., "Red", "Yellow", "Green", "Spare")
        libcode: Library/asset code (e.g., "A000001")
        device_number: Optional device number for large display
        width: Image width in pixels
        height: Image height in pixels
        bg_color: Background RGB tuple
        text_color: Text RGB tuple
        accent_color: Accent color RGB tuple
        show_serial: Whether to show serial number
        show_trolley: Whether to show trolley name
        show_libcode: Whether to show library code
        show_barcodes: Whether to show Code128 barcodes
        template_path: Optional path to background image template

    Returns:
        Base64-encoded PNG image string
    """
    if not PILLOW_AVAILABLE:
        raise RuntimeError("Pillow is not installed. Run: pip install Pillow")

    # Auto-detect template if not specified
    if template_path is None and os.path.exists(DEFAULT_TEMPLATE_PATH):
        template_path = DEFAULT_TEMPLATE_PATH
        print(f"[WALLPAPER] Using template: {template_path}")

    # Create image or load template (use RGBA for transparency support)
    if template_path:
        try:
            img = Image.open(template_path)
            img = img.resize((width, height), Image.Resampling.LANCZOS)
            # Convert to RGBA for transparency support
            if img.mode != 'RGBA':
                img = img.convert('RGBA')
        except Exception as e:
            print(f"[WALLPAPER] Failed to load template: {e}, using solid color")
            img = Image.new('RGBA', (width, height), bg_color + (255,))
    else:
        img = Image.new('RGBA', (width, height), bg_color + (255,))

    # Create overlay for transparent elements
    overlay = Image.new('RGBA', img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    # Try to load fonts, fall back to default
    try:
        # Try square/blocky monospace fonts first for label, then fallback to sans
        square_font_paths = [
            '/usr/share/fonts/truetype/dejavu/DejaVuSansMono-Bold.ttf',  # Square monospace
            '/usr/share/fonts/TTF/DejaVuSansMono-Bold.ttf',
            '/usr/share/fonts/truetype/liberation/LiberationMono-Bold.ttf',
            '/usr/share/fonts/truetype/ubuntu/UbuntuMono-Bold.ttf',
            '/usr/share/fonts/truetype/freefont/FreeMono.ttf',
            '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',  # Fallback
            '/usr/share/fonts/TTF/DejaVuSans-Bold.ttf',
        ]

        font_large = None
        font_medium = None
        font_small = None
        label_font_path = None

        for font_path in square_font_paths:
            try:
                font_large = ImageFont.truetype(font_path, 81)    # 10% smaller
                font_medium = ImageFont.truetype(font_path, 45)
                font_small = ImageFont.truetype(font_path, 30)
                label_font_path = font_path
                print(f"[WALLPAPER] Using font: {font_path}")
                break
            except (OSError, IOError):
                continue

        if not font_large:
            # Fall back to default font
            font_large = ImageFont.load_default()
            font_medium = font_large
            font_small = font_large
    except Exception:
        font_large = ImageFont.load_default()
        font_medium = font_large
        font_small = font_large
        label_font_path = None

    # Get trolley color from config
    from devices import get_trolley_color
    hex_color = get_trolley_color(trolley)
    hex_color = hex_color.lstrip('#')
    trolley_color = (int(hex_color[:2], 16), int(hex_color[2:4], 16), int(hex_color[4:6], 16)) if len(hex_color) == 6 else accent_color

    # Fill background with trolley color (only if no template)
    if not template_path:
        base_draw = ImageDraw.Draw(img)
        base_draw.rectangle([(0, 0), (width, height)], fill=trolley_color + (255,))

    # Position text in bottom-right area (visible in both portrait and landscape)
    margin = 100
    padding = 10  # Super tight padding

    # Content width - label and barcodes will all be this width
    content_width = 470
    fixed_panel_width = content_width + (padding * 2)  # Panel wraps tightly around content
    barcode_width = content_width  # Both barcodes same width as label
    serial_barcode_height = 117
    libcode_barcode_height = 180

    print(f"[WALLPAPER] Content width: {content_width}px, panel: {fixed_panel_width}px")

    # Trolley text removed - label already contains trolley color in name
    trolley_height = 0

    # Convert label to uppercase for cleaner look
    device_label_upper = device_label.upper()

    # Render label at base size, then scale to match barcode width
    label_font = font_large
    label_bbox = draw.textbbox((0, 0), device_label_upper, font=label_font)
    natural_label_width = label_bbox[2] - label_bbox[0]
    natural_label_height = label_bbox[3] - label_bbox[1]

    # Create temporary image for label text (minimal extra space)
    label_img = Image.new('RGBA', (natural_label_width + 10, natural_label_height + 10), (0, 0, 0, 0))
    label_draw = ImageDraw.Draw(label_img)
    label_draw.text((5, 2), device_label_upper, font=label_font, fill=trolley_color + (255,))

    # Scale label to exact barcode width, keep proportional height
    label_width = content_width
    label_height = int((natural_label_height + 10) * (content_width / (natural_label_width + 10)))
    label_img = label_img.resize((label_width, label_height), Image.Resampling.LANCZOS)

    # Fixed panel width
    panel_width = fixed_panel_width

    # Calculate panel height (super tight spacing)
    panel_height = label_height + padding * 2
    if show_barcodes and BARCODE_AVAILABLE:
        # Minimal spacing between elements
        panel_height += serial_barcode_height + 8  # Serial barcode
        if libcode:
            panel_height += libcode_barcode_height + 8  # Libcode barcode

    # Position panel in bottom-right (raised up to avoid dock area)
    panel_x = width - panel_width - margin
    panel_y = height - panel_height - margin - 650  # Raised 450px total

    # Draw semi-transparent background panel
    draw.rounded_rectangle(
        [(panel_x, panel_y), (panel_x + panel_width, panel_y + panel_height)],
        radius=12,
        fill=(0, 0, 0, 140)  # Semi-transparent black
    )

    # Paste the scaled label image - right-aligned (same width as barcodes)
    label_x = panel_x + padding
    label_y = panel_y + padding
    # Will paste after compositing overlay

    # Position for barcodes (below label, minimal spacing)
    current_y = label_y + label_height + 8

    # Composite overlay (panel background) onto base image
    img = Image.alpha_composite(img, overlay)

    # Paste the scaled label image (same width as barcodes)
    img.paste(label_img, (label_x, label_y), label_img)
    print(f"[WALLPAPER] Label pasted at ({label_x}, {label_y}), size={label_img.size}")

    # Add barcodes (all same width as label)
    print(f"[WALLPAPER] Barcode settings: show_barcodes={show_barcodes}, BARCODE_AVAILABLE={BARCODE_AVAILABLE}")
    if show_barcodes and BARCODE_AVAILABLE:
        # All elements at same x position (same width)
        content_x = panel_x + padding

        # Serial number barcode
        print(f"[WALLPAPER] Generating serial barcode for: {serial_number}")
        serial_barcode = generate_barcode_image(serial_number, barcode_width, serial_barcode_height)
        if serial_barcode:
            barcode_y = int(current_y)
            print(f"[WALLPAPER] Pasting serial barcode at ({content_x}, {barcode_y}), size={serial_barcode.size}")
            img.paste(serial_barcode, (content_x, barcode_y), serial_barcode)
            current_y += serial_barcode.size[1] + 8  # Minimal spacing
        else:
            print("[WALLPAPER] Serial barcode generation returned None")

        # Libcode barcode
        if libcode:
            print(f"[WALLPAPER] Generating libcode barcode for: {libcode}")
            libcode_barcode = generate_barcode_image(libcode, barcode_width, libcode_barcode_height)
            if libcode_barcode:
                barcode_y = int(current_y)
                print(f"[WALLPAPER] Pasting libcode barcode at ({content_x}, {barcode_y}), size={libcode_barcode.size}")
                img.paste(libcode_barcode, (content_x, barcode_y), libcode_barcode)
            else:
                print("[WALLPAPER] Libcode barcode generation returned None")
    else:
        print(f"[WALLPAPER] Skipping barcodes: show_barcodes={show_barcodes}, BARCODE_AVAILABLE={BARCODE_AVAILABLE}")

    # Convert to RGB for final output (PNG doesn't need alpha for this use case)
    img = img.convert('RGB')

    # Convert to base64 PNG
    buffer = io.BytesIO()
    img.save(buffer, format='PNG', optimize=True)
    buffer.seek(0)

    return base64.b64encode(buffer.getvalue()).decode('utf-8')


def generate_fleet_wallpapers(trolley_data: dict, **kwargs) -> dict:
    """
    Generate wallpapers for all devices in the fleet.

    Args:
        trolley_data: Dictionary mapping serial numbers to device info
        **kwargs: Additional arguments passed to generate_device_wallpaper

    Returns:
        Dictionary mapping serial numbers to base64 wallpaper strings
    """
    if not PILLOW_AVAILABLE:
        raise RuntimeError("Pillow is not installed. Run: pip install Pillow")

    wallpapers = {}
    ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

    for serial, info in trolley_data.items():
        try:
            wallpaper = generate_device_wallpaper(
                device_label=info.get('label', serial),
                serial_number=serial,
                trolley=info.get('trolley', 'Unknown'),
                libcode=info.get('libcode'),
                **kwargs
            )
            wallpapers[serial] = wallpaper
            print(f"[{ts}] [WALLPAPER] Generated wallpaper for {info.get('label', serial)}")
        except Exception as e:
            print(f"[{ts}] [WALLPAPER] Failed to generate for {serial}: {e}")
            wallpapers[serial] = None

    return wallpapers
