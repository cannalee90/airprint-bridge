#include <CoreGraphics/CoreGraphics.h>
#include <ImageIO/ImageIO.h>
#include <cups/raster.h>
#include <cups/pwg.h>
#include <math.h>
#include <mach/mach.h>
#include <pthread.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <sys/resource.h>
#include <unistd.h>

#define REQUIRE(ok) do { if (!(ok)) { fprintf(stderr, "변환 오류 %d\n", __LINE__); exit(1); } } while (0)
enum { MAX_PAGES = 30, MAX_PIXELS = 50000000 };

// 변환 프로세스 하나는 한 작업만 처리한다.
static pwg_media_t *paper;
static unsigned dpi, left, right, top, bottom;
static const char *sides, *back;
static bool force_color;

static unsigned margin(const char *value) {
    int n = atoi(value);
    REQUIRE(n >= 0 && n <= 5000);
    return (n * dpi + 2539) / 2540;
}

static void limit(int kind, rlim_t max) {
    struct rlimit bounds = {max, max};
    REQUIRE(setrlimit(kind, &bounds) == 0);
}

// macOS의 가상 주소 공간에는 공유 프레임워크도 포함되므로 실제 점유량을 감시한다.
static void *watch_memory(void *) {
    while (true) {
        task_vm_info_data_t info;
        mach_msg_type_number_t count = TASK_VM_INFO_COUNT;
        if (task_info(mach_task_self(), TASK_VM_INFO, (task_info_t)&info, &count) != KERN_SUCCESS ||
            info.phys_footprint > 768ULL * 1024 * 1024) _exit(1);
        usleep(50000);
    }
}

static void check_size(size_t w, size_t h) {
    REQUIRE(w && h && w <= 16000 && h <= 16000 && w * h <= MAX_PIXELS);
}

static void page(cups_raster_t *out, CGPDFPageRef pdf, CGImageRef image, bool gray) {
    cups_page_header2_t h;
    REQUIRE(cupsRasterInitPWGHeader(&h, paper,
                                    gray ? "sgray_8" : "srgb_8", dpi, dpi, sides, back));
    h.NumCopies = 1;
    unsigned w = h.cupsWidth, height = h.cupsHeight;
    CGColorSpaceRef space = CGColorSpaceCreateWithName(gray ? kCGColorSpaceGenericGrayGamma2_2 : kCGColorSpaceSRGB);
    CGContextRef ctx = CGBitmapContextCreate(NULL, w, height, 8, w * (gray ? 1 : 4), space,
                                            gray ? kCGImageAlphaNone : kCGImageAlphaNoneSkipLast);
    CGColorSpaceRelease(space);
    REQUIRE(ctx);
    CGRect area = CGRectMake(left, bottom, w - left - right, height - top - bottom);
    CGContextSetGrayFillColor(ctx, 1, 1);
    CGContextFillRect(ctx, CGRectMake(0, 0, w, height));
    CGContextClipToRect(ctx, area);
    if (pdf) {
        // PDF 변환은 큰 페이지를 줄이기만 하므로 먼저 1포인트를 1/72인치로 맞춘다.
        CGFloat pixelsPerPoint = h.HWResolution[0] / 72.0;
        CGContextScaleCTM(ctx, pixelsPerPoint, pixelsPerPoint);
        CGRect points = CGRectApplyAffineTransform(area, CGAffineTransformMakeScale(
            1 / pixelsPerPoint, 1 / pixelsPerPoint));
        CGContextConcatCTM(ctx, CGPDFPageGetDrawingTransform(pdf, kCGPDFCropBox, points, 0, true));
        CGContextDrawPDFPage(ctx, pdf);
    } else {
        double iw = CGImageGetWidth(image), ih = CGImageGetHeight(image);
        double scale = fmin(area.size.width / iw, area.size.height / ih);
        CGContextDrawImage(ctx, CGRectMake(CGRectGetMidX(area) - iw * scale / 2, CGRectGetMidY(area) - ih * scale / 2,
                                          iw * scale, ih * scale), image);
    }
    CGContextFlush(ctx);
    REQUIRE(cupsRasterWriteHeader2(out, &h));
    unsigned char *row = CGBitmapContextGetData(ctx);
    for (unsigned y = 0; y < height; ++y, row += CGBitmapContextGetBytesPerRow(ctx)) {
        if (!gray) {
            for (unsigned x = 0; x < w; ++x)
                memmove(row + 3*x, row + 4*x, 3);
        }
        REQUIRE(cupsRasterWritePixels(out, row, h.cupsBytesPerLine) == h.cupsBytesPerLine);
    }
    CGContextRelease(ctx);
}

static int dimension(CFDictionaryRef props, CFStringRef key) {
    int n;
    CFNumberRef value = CFDictionaryGetValue(props, key);
    REQUIRE(value && CFNumberGetValue(value, kCFNumberIntType, &n));
    return n;
}

static void draw_file(cups_raster_t *out, CFDataRef data, bool pdf, bool gray) {
    if (pdf) {
        CGDataProviderRef src = CGDataProviderCreateWithCFData(data);
        CGPDFDocumentRef doc = CGPDFDocumentCreateWithProvider(src);
        REQUIRE(doc && CGPDFDocumentIsUnlocked(doc) && CGPDFDocumentAllowsPrinting(doc));
        size_t count = CGPDFDocumentGetNumberOfPages(doc);
        REQUIRE(count && count <= MAX_PAGES);
        for (size_t i = 1; i <= count; i++) {
            CGPDFPageRef p = CGPDFDocumentGetPage(doc, i);
            REQUIRE(p && !CGRectIsEmpty(CGPDFPageGetBoxRect(p, kCGPDFCropBox)));
            page(out, p, NULL, gray);
        }
        CGPDFDocumentRelease(doc);
        CGDataProviderRelease(src);
        return;
    }
    CGImageSourceRef src = CGImageSourceCreateWithData(data, NULL);
    REQUIRE(src && CGImageSourceGetCount(src) == 1 && CGImageSourceGetStatus(src) == kCGImageStatusComplete);
    CFDictionaryRef props = CGImageSourceCopyPropertiesAtIndex(src, 0, NULL);
    REQUIRE(props);
    check_size(dimension(props, kCGImagePropertyPixelWidth), dimension(props, kCGImagePropertyPixelHeight));
    CFRelease(props);
    const void *keys[] = {kCGImageSourceCreateThumbnailFromImageAlways,
                          kCGImageSourceCreateThumbnailWithTransform, kCGImageSourceThumbnailMaxPixelSize};
    int size = 7015;
    CFNumberRef pixels = CFNumberCreate(NULL, kCFNumberIntType, &size);
    const void *values[] = {kCFBooleanTrue, kCFBooleanTrue, pixels};
    CFDictionaryRef opts = CFDictionaryCreate(NULL, keys, values, 3, NULL, NULL);
    CGImageRef img = CGImageSourceCreateThumbnailAtIndex(src, 0, opts);
    REQUIRE(img);
    page(out, NULL, img, gray);
    CGImageRelease(img);
    CFRelease(opts);
    CFRelease(pixels);
    CFRelease(src);
}

typedef struct { const UInt8 *ptr; size_t left; } Input;

static ssize_t take(void *ctx, unsigned char *buf, size_t len) {
    Input *input = ctx;
    if (len > input->left) len = input->left;
    memcpy(buf, input->ptr, len);
    input->ptr += len;
    input->left -= len;
    return len;
}

static void draw_raster(cups_raster_t *out, CFDataRef data, bool gray) {
    Input input = {CFDataGetBytePtr(data), (size_t)CFDataGetLength(data)};
    cups_raster_t *in = cupsRasterOpenIO(take, &input, CUPS_RASTER_READ);
    REQUIRE(in);
    unsigned count = 0;
    cups_page_header2_t h;
    while (cupsRasterReadHeader2(in, &h)) {
        REQUIRE(++count <= MAX_PAGES);
        check_size(h.cupsWidth, h.cupsHeight);
        REQUIRE(h.HWResolution[0] == h.HWResolution[1] &&
                (h.HWResolution[0] == 300 || h.HWResolution[0] == 600));
        bool mono = h.cupsColorSpace == CUPS_CSPACE_SW;
        unsigned channels = mono ? 1 : 3;
        REQUIRE((mono || h.cupsColorSpace == CUPS_CSPACE_SRGB) && h.cupsBitsPerColor == 8 &&
                h.cupsBitsPerPixel == 8 * channels && h.cupsColorOrder == CUPS_ORDER_CHUNKED &&
                h.cupsBytesPerLine == h.cupsWidth * channels);
        unsigned len = h.cupsHeight * h.cupsBytesPerLine;
        unsigned char *buf = malloc(len);
        REQUIRE(buf && cupsRasterReadPixels(in, buf, len) == len);
        CGDataProviderRef provider = CGDataProviderCreateWithData(NULL, buf, len, NULL);
        CGColorSpaceRef space = CGColorSpaceCreateWithName(mono ? kCGColorSpaceGenericGrayGamma2_2 : kCGColorSpaceSRGB);
        CGImageRef img = CGImageCreate(h.cupsWidth, h.cupsHeight, 8, channels * 8, h.cupsBytesPerLine,
                                       space, kCGImageAlphaNone, provider, NULL, true, kCGRenderingIntentDefault);
        REQUIRE(img);
        page(out, NULL, img, gray || (mono && !force_color));
        CGImageRelease(img);
        CGColorSpaceRelease(space);
        CGDataProviderRelease(provider);
        free(buf);
    }
    REQUIRE(count && !input.left);
    cupsRasterClose(in);
}

int main(int argc, char **argv) {
    REQUIRE(argc == 11);
    force_color = !strcmp(argv[2], "color");
    paper = pwgMediaForPWG(argv[3]);
    dpi = atoi(argv[4]);
    REQUIRE(paper && (dpi == 300 || dpi == 600));
    sides = argv[5];
    back = !strcmp(sides, "one-sided") ? NULL : argv[6];
    left = margin(argv[7]);
    right = margin(argv[8]);
    top = margin(argv[9]);
    bottom = margin(argv[10]);
    pthread_t watcher;
    REQUIRE(pthread_create(&watcher, NULL, watch_memory, NULL) == 0);
    limit(RLIMIT_CPU, 90);
    limit(RLIMIT_FSIZE, 512 * 1024 * 1024);
    limit(RLIMIT_CORE, 0);
    CFMutableDataRef data = CFDataCreateMutable(NULL, 0);
    UInt8 buf[65536];
    ssize_t n;
    while ((n = read(STDIN_FILENO, buf, sizeof(buf))) > 0) {
        REQUIRE(CFDataGetLength(data) + n <= 64 * 1024 * 1024);
        CFDataAppendBytes(data, buf, n);
    }
    REQUIRE(!n && CFDataGetLength(data));
    cups_raster_t *out = cupsRasterOpen(STDOUT_FILENO, CUPS_RASTER_WRITE_PWG);
    REQUIRE(out);
    bool gray = !strcmp(argv[2], "monochrome");
    if (!strcmp(argv[1], "image/urf") || !strcmp(argv[1], "image/pwg-raster"))
        draw_raster(out, data, gray);
    else
        draw_file(out, data, !strcmp(argv[1], "application/pdf"), gray);
    cupsRasterClose(out);
    CFRelease(data);
}
