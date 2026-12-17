// 단색 문서를 만들고 전송된 PWG의 모든 행에서 여백을 확인한다.
#include <CoreGraphics/CoreGraphics.h>
#include <ImageIO/ImageIO.h>
#include <cups/raster.h>
#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static void sample(CGContextRef ctx) {
    CGContextSetRGBFillColor(ctx, 1, 0, 0, 1);
    CGContextFillRect(ctx, CGRectMake(0,0,595,842));
}

static void generate(const char *format, int count) {
    CFMutableDataRef data = CFDataCreateMutable(NULL,0);
    if (!strcmp(format,"pdf")) {
        CGDataConsumerRef dest = CGDataConsumerCreateWithCFData(data);
        CGRect box = CGRectMake(0,0,595,842);
        CGContextRef ctx = CGPDFContextCreate(dest, &box, NULL);
        for (int i=0; i<count; ++i) {
            CGPDFContextBeginPage(ctx,NULL);
            sample(ctx);
            CGPDFContextEndPage(ctx);
        }
        CGPDFContextClose(ctx);
        CGContextRelease(ctx);
        CGDataConsumerRelease(dest);
    } else {
        CGColorSpaceRef space = CGColorSpaceCreateWithName(kCGColorSpaceSRGB);
        CGContextRef ctx = CGBitmapContextCreate(NULL,595,842,8,595*4,space,kCGImageAlphaNoneSkipLast);
        sample(ctx);
        CGImageRef img = CGBitmapContextCreateImage(ctx);
        CFStringRef type = !strcmp(format,"png") ? CFSTR("public.png") : CFSTR("public.jpeg");
        CGImageDestinationRef dst = CGImageDestinationCreateWithData(data,type,1,NULL);
        CGImageDestinationAddImage(dst,img,NULL);
        assert(CGImageDestinationFinalize(dst));
        CFRelease(dst);
        CGImageRelease(img);
        CGContextRelease(ctx);
        CGColorSpaceRelease(space);
    }
    fwrite(CFDataGetBytePtr(data),1,CFDataGetLength(data),stdout);
    CFRelease(data);
}

static void raster(const char *format, int count, int channels) {
    cups_raster_t *out = cupsRasterOpen(1, !strcmp(format,"urf") ? CUPS_RASTER_WRITE_APPLE : CUPS_RASTER_WRITE_PWG);
    cups_page_header2_t h = {0};
    h.cupsInteger[0] = count;
    h.HWResolution[0] = h.HWResolution[1] = 300;
    h.cupsWidth = 2480;
    h.cupsHeight = 3507;
    h.cupsBitsPerColor = 8;
    h.cupsBitsPerPixel = channels*8;
    h.cupsColorSpace = channels == 1 ? CUPS_CSPACE_SW : CUPS_CSPACE_SRGB;
    h.cupsNumColors = channels;
    h.cupsBytesPerLine = h.cupsWidth*channels;
    unsigned char row[2480*3] = {0};
    if (channels == 3)
        for (unsigned i=0; i<sizeof(row); i+=3) row[i] = 255;
    for (int n=0; n<count; ++n) {
        assert(cupsRasterWriteHeader2(out,&h));
        for (unsigned y=0; y<h.cupsHeight; ++y)
            assert(cupsRasterWritePixels(out,row,h.cupsBytesPerLine)==h.cupsBytesPerLine);
    }
    cupsRasterClose(out);
}

static int inspect(void) {
    cups_raster_t *in = cupsRasterOpen(0, CUPS_RASTER_READ);
    cups_page_header2_t h;
    while (cupsRasterReadHeader2(in,&h)) {
        unsigned char row[4960*3];
        if (h.cupsWidth != 4960 || h.cupsHeight != 7015 || h.cupsBytesPerLine > sizeof(row)) return 1;
        unsigned channels = h.cupsColorSpace==CUPS_CSPACE_SW ? 1 : 3;
        if (h.cupsBytesPerLine != channels*4960 || h.cupsBitsPerColor != 8) return 1;
        if (h.cupsBitsPerPixel != channels*8 || h.cupsNumColors != channels) return 1;
        int left = 4960, right = -1, top = 7015, bottom = -1;
        for (int y=0; y<7015; ++y) {
            if (cupsRasterReadPixels(in,row,h.cupsBytesPerLine)!=h.cupsBytesPerLine) return 1;
            for (int x=0; x<4960; ++x) {
                const unsigned char *p = row + x*channels;
                if (p[0]==255 && (channels==1 || (p[1]==255 && p[2]==255))) continue;
                if (x < left) left = x;
                if (x > right) right = x;
                if (y < top) top = y;
                bottom = y;
            }
            if (y==3500) {
                unsigned char *center = row + 2480*channels;
                if (channels==1 ? center[0]>=240 : (center[0]<220 || center[1]>30 || center[2]>30)) return 1;
            }
        }
        printf("%u %u %u %u %d %d %d %d\n", h.HWResolution[0], h.HWResolution[1],
               h.cupsColorSpace, h.NumCopies, left, right, top, bottom);
    }
    cupsRasterClose(in);
    return 0;
}

int main(int argc, char **argv) {
    if (argc==1) return inspect();
    if (argc==4) raster(argv[1],atoi(argv[2]),atoi(argv[3]));
    else generate(argv[1],atoi(argv[2]));
}
