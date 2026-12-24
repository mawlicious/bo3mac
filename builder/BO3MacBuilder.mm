#import <Cocoa/Cocoa.h>
#include <CommonCrypto/CommonDigest.h>
#include <fcntl.h>
#include <unistd.h>
#include <cmath>
#include <string>
#include <vector>
#include "game_locator.h"

// =========================================================================
// BO3 Mac Builder.app — point it at Black Ops III, press Build, play.
//
// The app checks the game and Apple's developer tools, then runs the kit in its
// Resources (tools/build_game.py) and shows its progress. The kit holds everything
// but the player's own game, so nothing is downloaded and nothing else is installed.
// =========================================================================

#ifndef BO3_STOCK_SHA256
#error "BO3_STOCK_SHA256 must be defined (see tools/make_builder.sh)"
#endif

static const CGFloat kWidth  = 640.0;
static const CGFloat kMargin = 24.0;
static NSString *const kCommandLineTools = @"/Library/Developer/CommandLineTools";
static NSString *const kSavedGameKey     = @"GameFolder";

typedef NS_ENUM(NSInteger, Status) { StatusNone, StatusBusy, StatusGood, StatusBad };
typedef NS_ENUM(NSInteger, Phase) { PhaseReady, PhaseBuilding, PhaseDone, PhaseFailed };

static NSColor *amber() { return [NSColor colorWithSRGBRed:1.0 green:0.55 blue:0.10 alpha:1.0]; }
static NSString *ns(const std::string &s) { return [NSString stringWithUTF8String:s.c_str()] ?: @""; }

// Lowercase hex SHA-256 of a file, or "" when it cannot be read.
static std::string sha256_file(const std::string &path) {
    int fd = open(path.c_str(), O_RDONLY | O_CLOEXEC);
    if (fd < 0) return "";
    CC_SHA256_CTX ctx;
    CC_SHA256_Init(&ctx);
    std::vector<uint8_t> buf(1 << 20);
    ssize_t n;
    while ((n = read(fd, buf.data(), buf.size())) > 0) CC_SHA256_Update(&ctx, buf.data(), (CC_LONG)n);
    close(fd);
    if (n < 0) return "";
    unsigned char digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256_Final(digest, &ctx);
    std::string hex;
    for (unsigned char b : digest) {
        char h[3];
        snprintf(h, sizeof(h), "%02x", b);
        hex += h;
    }
    return hex;
}

// Runs a short command and returns its trimmed standard output, or nil when it fails.
static NSString *run_tool(NSString *path, NSArray<NSString *> *args, NSString *developerDir) {
    NSTask *task = [[NSTask alloc] init];
    task.executableURL = [NSURL fileURLWithPath:path];
    task.arguments = args;
    if (developerDir) {
        NSMutableDictionary *env = [[NSProcessInfo processInfo].environment mutableCopy];
        env[@"DEVELOPER_DIR"] = developerDir;
        task.environment = env;
    }
    NSPipe *out = [NSPipe pipe];
    task.standardInput = [NSFileHandle fileHandleWithNullDevice];
    task.standardOutput = out;
    task.standardError = [NSFileHandle fileHandleWithNullDevice];
    if (![task launchAndReturnError:nil]) return nil;
    NSData *data = [out.fileHandleForReading readDataToEndOfFile];
    [task waitUntilExit];
    if (task.terminationStatus != 0) return nil;
    NSString *text = [[NSString alloc] initWithData:data encoding:NSUTF8StringEncoding] ?: @"";
    return [text stringByTrimmingCharactersInSet:[NSCharacterSet whitespaceAndNewlineCharacterSet]];
}

// The developer directory to build with, or nil. A tool is only run once its files are known to
// be there: running a missing one makes macOS open the installer on its own.
static NSString *find_developer_dir(NSString **description) {
    NSMutableArray<NSString *> *dirs = [NSMutableArray array];
    NSString *selected = run_tool(@"/usr/bin/xcode-select", @[ @"-p" ], nil);
    if (selected.length) [dirs addObject:selected];
    if (![dirs containsObject:kCommandLineTools]) [dirs addObject:kCommandLineTools];

    NSFileManager *fm = [NSFileManager defaultManager];
    for (NSString *dir in dirs) {
        NSString *toolchain = [dir stringByAppendingPathComponent:@"Toolchains/XcodeDefault.xctoolchain/usr/bin/clang"];
        BOOL isXcode = [fm isExecutableFileAtPath:toolchain];
        if (!isXcode && ![fm isExecutableFileAtPath:[dir stringByAppendingPathComponent:@"usr/bin/clang"]]) continue;
        if (![fm isExecutableFileAtPath:[dir stringByAppendingPathComponent:@"usr/bin/python3"]]) continue;
        // These fail when Xcode's license was never accepted; the Command Line Tools may still work.
        NSString *clang = run_tool(@"/usr/bin/clang", @[ @"--version" ], dir);
        NSString *sdk = run_tool(@"/usr/bin/xcrun", @[ @"--show-sdk-path" ], dir);
        if (!clang.length || !sdk.length || !run_tool(@"/usr/bin/python3", @[ @"-c", @"" ], dir)) continue;
        *description = [NSString stringWithFormat:@"%@ ready — %@", isXcode ? @"Xcode" : @"Command Line Tools",
                        [clang componentsSeparatedByString:@"\n"].firstObject];
        return dir;
    }
    return nil;
}

static NSTextField *make_label(NSString *text, NSFont *font, NSColor *color) {
    NSTextField *tf = [NSTextField labelWithString:text];
    tf.font = font;
    tf.textColor = color;
    return tf;
}

static NSTextField *make_wrapping_label(NSFont *font, NSColor *color) {
    NSTextField *tf = [NSTextField wrappingLabelWithString:@""];
    tf.font = font;
    tf.textColor = color;
    tf.selectable = NO;  // or it takes the focus, and shows as selected, when the window opens
    return tf;
}

static CGFloat text_height(NSTextField *tf, CGFloat width) {
    if (!tf.stringValue.length) return 0;
    // Labels inset their text by 2 points on each side.
    NSRect r = [tf.stringValue boundingRectWithSize:NSMakeSize(width - 4, 10000)
                                            options:NSStringDrawingUsesLineFragmentOrigin
                                         attributes:@{ NSFontAttributeName : tf.font }];
    return std::ceil(r.size.height) + 2;
}

// ---- Views (all flipped: y grows downwards) ---------------------------------------------------

// The dashed "drop here" box.
@interface DropZoneView : NSView
@property(nonatomic) BOOL highlighted;
@end

@implementation DropZoneView
- (BOOL)isFlipped { return YES; }
- (void)setHighlighted:(BOOL)on { _highlighted = on; self.needsDisplay = YES; }
- (void)drawRect:(NSRect)dirty {
    (void)dirty;
    NSBezierPath *path = [NSBezierPath bezierPathWithRoundedRect:NSInsetRect(self.bounds, 1, 1) xRadius:9 yRadius:9];
    [[amber() colorWithAlphaComponent:_highlighted ? 0.18 : 0.04] setFill];
    [path fill];
    const CGFloat dash[] = { 6, 4 };
    [path setLineDash:dash count:2 phase:0];
    path.lineWidth = 1.5;
    [(_highlighted ? amber() : [NSColor colorWithWhite:1.0 alpha:0.28]) setStroke];
    [path stroke];
}
@end

// A numbered step: badge, title, status line and one optional row of controls.
@interface CardView : NSView
@property(nonatomic, readonly) Status status;
@property(nonatomic) NSView *controls;  // its height is kept, its width follows the card
- (instancetype)initWithNumber:(NSInteger)number title:(NSString *)title;
- (void)setStatus:(Status)status text:(NSString *)text;
- (CGFloat)layoutForWidth:(CGFloat)width;
@end

@implementation CardView {
    NSInteger            _number;
    NSTextField         *_title;
    NSTextField         *_text;
    NSProgressIndicator *_spinner;
}
- (instancetype)initWithNumber:(NSInteger)number title:(NSString *)title {
    if ((self = [super initWithFrame:NSZeroRect])) {
        _number = number;
        _title = make_label(title, [NSFont systemFontOfSize:14 weight:NSFontWeightSemibold], [NSColor labelColor]);
        _text = make_wrapping_label([NSFont systemFontOfSize:12], [NSColor secondaryLabelColor]);
        _spinner = [[NSProgressIndicator alloc] initWithFrame:NSZeroRect];
        _spinner.style = NSProgressIndicatorStyleSpinning;
        _spinner.controlSize = NSControlSizeSmall;
        _spinner.displayedWhenStopped = NO;
        for (NSView *v in @[ _title, _text, _spinner ]) [self addSubview:v];
    }
    return self;
}
- (BOOL)isFlipped { return YES; }
- (void)setControls:(NSView *)controls {
    [_controls removeFromSuperview];
    _controls = controls;
    if (controls) [self addSubview:controls];
}
- (void)setStatus:(Status)status text:(NSString *)text {
    _status = status;
    _text.stringValue = text;
    _text.textColor = status == StatusBad ? [NSColor systemOrangeColor] : [NSColor secondaryLabelColor];
    if (status == StatusBusy) [_spinner startAnimation:nil]; else [_spinner stopAnimation:nil];
    self.needsDisplay = YES;
}
- (CGFloat)layoutForWidth:(CGFloat)width {
    const CGFloat x = 58, w = width - x - 16;
    _title.frame = NSMakeRect(x, 13, w - 24, 20);
    _spinner.frame = NSMakeRect(width - 32, 15, 16, 16);
    CGFloat y = 35;
    if (CGFloat h = text_height(_text, w)) {
        _text.frame = NSMakeRect(x, y, w, h);
        y += h + 2;
    }
    if (_controls && !_controls.hidden) {
        y += 8;
        _controls.frame = NSMakeRect(x, y, w, NSHeight(_controls.frame));
        y += NSHeight(_controls.frame);
    }
    return y + 14;
}
- (void)drawRect:(NSRect)dirty {
    (void)dirty;
    NSBezierPath *card = [NSBezierPath bezierPathWithRoundedRect:NSInsetRect(self.bounds, 0.5, 0.5) xRadius:12 yRadius:12];
    [[NSColor colorWithWhite:1.0 alpha:0.045] setFill];
    [card fill];
    [[NSColor colorWithWhite:1.0 alpha:0.09] setStroke];
    [card stroke];

    NSColor *color = _status == StatusGood ? [NSColor systemGreenColor]
                   : _status == StatusBad  ? [NSColor systemOrangeColor] : amber();
    NSRect badge = NSMakeRect(16, 14, 28, 28);
    [[color colorWithAlphaComponent:0.18] setFill];
    [[NSBezierPath bezierPathWithOvalInRect:badge] fill];
    if (_status == StatusGood) {
        NSBezierPath *check = [NSBezierPath bezierPath];
        [check moveToPoint:NSMakePoint(NSMinX(badge) + 8.5, NSMinY(badge) + 14.5)];
        [check lineToPoint:NSMakePoint(NSMinX(badge) + 12.5, NSMinY(badge) + 18.5)];
        [check lineToPoint:NSMakePoint(NSMinX(badge) + 20, NSMinY(badge) + 10)];
        check.lineWidth = 2.2;
        check.lineCapStyle = NSLineCapStyleRound;
        check.lineJoinStyle = NSLineJoinStyleRound;
        [color setStroke];
        [check stroke];
    } else {
        NSString *n = [NSString stringWithFormat:@"%ld", (long)_number];
        NSDictionary *attrs = @{ NSFontAttributeName : [NSFont systemFontOfSize:13 weight:NSFontWeightBold],
                                 NSForegroundColorAttributeName : color };
        NSSize size = [n sizeWithAttributes:attrs];
        [n drawAtPoint:NSMakePoint(NSMidX(badge) - size.width / 2, NSMidY(badge) - size.height / 2) withAttributes:attrs];
    }
}
@end

// The window's content. The game can be dropped anywhere on it.
@interface RootView : NSView
@property(nonatomic, copy) BOOL (^acceptsDrop)(void);
@property(nonatomic, copy) void (^onHover)(BOOL inside);
@property(nonatomic, copy) void (^onDrop)(NSString *path);
@end

@implementation RootView
- (BOOL)isFlipped { return YES; }
- (void)drawRect:(NSRect)dirty {
    [[NSColor colorWithSRGBRed:0.075 green:0.072 blue:0.082 alpha:1.0] setFill];
    NSRectFill(dirty);
}
- (NSString *)pathFrom:(id<NSDraggingInfo>)info {
    NSArray<NSURL *> *urls = [info.draggingPasteboard readObjectsForClasses:@[ [NSURL class] ]
                                                                    options:@{ NSPasteboardURLReadingFileURLsOnlyKey : @YES }];
    return urls.firstObject.path;
}
- (NSDragOperation)draggingEntered:(id<NSDraggingInfo>)info {
    if (!_acceptsDrop() || ![self pathFrom:info]) return NSDragOperationNone;
    _onHover(YES);
    return NSDragOperationCopy;
}
- (void)draggingExited:(id<NSDraggingInfo>)info { (void)info; _onHover(NO); }
- (BOOL)performDragOperation:(id<NSDraggingInfo>)info {
    _onHover(NO);
    NSString *path = [self pathFrom:info];
    if (!path || !_acceptsDrop()) return NO;
    _onDrop(path);
    return YES;
}
@end

// ---- The app ----------------------------------------------------------------------------------

@interface BuilderDelegate : NSObject <NSApplicationDelegate, NSWindowDelegate>
@end

@implementation BuilderDelegate {
    NSWindow            *_win;
    RootView            *_root;
    NSImageView         *_icon;
    NSTextField         *_heading, *_subheading;
    CardView            *_gameCard, *_toolsCard, *_optionsCard;
    DropZoneView        *_dropZone;
    NSTextField         *_dropLabel;
    NSButton            *_chooseBtn, *_installBtn, *_crossplayBtn;
    NSTextField         *_footTitle, *_footText;
    NSProgressIndicator *_bar;
    NSButton            *_mainBtn, *_sideBtn, *_detailsBtn;
    NSScrollView        *_logScroll;
    NSTextView          *_log;

    Phase                _phase;
    std::string          _gameDir;
    NSUInteger           _gameCheck;       // the newest check; older ones are ignored
    NSString            *_developerDir;
    BOOL                 _checkingTools;
    NSDate              *_installStarted;  // Apple's installer was opened from here
    NSTimer             *_toolsTimer;

    NSTask              *_task;
    NSPipe              *_taskInput;       // the build stops when this closes
    NSDate              *_buildStarted;
    NSTimer             *_clock;
    NSInteger            _secondsLeft;     // -1: not known
    NSString            *_failure;         // first line shown in the footer, all of it in the log
    NSString            *_builtApp;
    NSControlStateValue  _builtCrossplay;  // the choice the running or last build was started with
    BOOL                 _stopped;
    id                   _activity;
}

// ---- Window

- (NSButton *)button:(NSString *)title action:(SEL)action {
    NSButton *b = [NSButton buttonWithTitle:title target:self action:action];
    b.bezelStyle = NSBezelStyleRounded;
    return b;
}

- (void)buildWindow {
    _win = [[NSWindow alloc] initWithContentRect:NSMakeRect(0, 0, kWidth, 560)
                                       styleMask:(NSWindowStyleMaskTitled | NSWindowStyleMaskClosable |
                                                  NSWindowStyleMaskMiniaturizable)
                                         backing:NSBackingStoreBuffered
                                           defer:NO];
    _win.title = @"BO3 Mac Builder";
    _win.releasedWhenClosed = NO;
    _win.appearance = [NSAppearance appearanceNamed:NSAppearanceNameDarkAqua];
    _win.titlebarAppearsTransparent = YES;
    _win.backgroundColor = [NSColor colorWithSRGBRed:0.075 green:0.072 blue:0.082 alpha:1.0];
    _win.delegate = self;

    __weak BuilderDelegate *weakSelf = self;
    _root = [[RootView alloc] initWithFrame:NSMakeRect(0, 0, kWidth, 560)];
    [_root registerForDraggedTypes:@[ NSPasteboardTypeFileURL ]];
    _root.acceptsDrop = ^BOOL { BuilderDelegate *s = weakSelf; return s && s->_phase != PhaseBuilding; };
    _root.onHover = ^(BOOL inside) { BuilderDelegate *s = weakSelf; if (s) s->_dropZone.highlighted = inside; };
    _root.onDrop = ^(NSString *path) { [weakSelf chooseGame:path]; };
    _win.contentView = _root;

    _icon = [[NSImageView alloc] initWithFrame:NSZeroRect];
    _icon.image = [NSApp applicationIconImage];
    _icon.imageScaling = NSImageScaleProportionallyUpOrDown;
    _heading = make_label(@"Black Ops III for Mac", [NSFont systemFontOfSize:24 weight:NSFontWeightBold], [NSColor labelColor]);
    _subheading = make_label(@"Builds a native Apple Silicon app from your own copy of the game.",
                             [NSFont systemFontOfSize:12.5], [NSColor secondaryLabelColor]);

    // 1. The game
    _gameCard = [[CardView alloc] initWithNumber:1 title:@"Your game"];
    _dropZone = [[DropZoneView alloc] initWithFrame:NSMakeRect(0, 0, 100, 52)];
    _dropLabel = make_label(@"", [NSFont systemFontOfSize:12.5], [NSColor secondaryLabelColor]);
    _dropLabel.lineBreakMode = NSLineBreakByTruncatingMiddle;
    _chooseBtn = [self button:@"Choose…" action:@selector(onChoose:)];
    [_dropZone addSubview:_dropLabel];
    [_dropZone addSubview:_chooseBtn];
    _gameCard.controls = _dropZone;

    // 2. Apple's developer tools
    _toolsCard = [[CardView alloc] initWithNumber:2 title:@"Apple's developer tools"];
    NSView *toolsRow = [[NSView alloc] initWithFrame:NSMakeRect(0, 0, 100, 28)];
    _installBtn = [self button:@"Install Command Line Tools" action:@selector(onInstallTools:)];
    _installBtn.frame = NSMakeRect(0, 0, 220, 28);
    [toolsRow addSubview:_installBtn];
    _toolsCard.controls = toolsRow;

    // 3. Options
    _optionsCard = [[CardView alloc] initWithNumber:3 title:@"Online play"];
    [_optionsCard setStatus:StatusGood  // set up already: nothing here has to be done
                       text:@"Join lobbies hosted on Windows. Turn this off only to play with the original Mac version."];
    _crossplayBtn = [NSButton checkboxWithTitle:@"Cross-play with Windows players" target:self
                                         action:@selector(onCrossplay:)];
    _crossplayBtn.state = NSControlStateValueOn;
    _crossplayBtn.frame = NSMakeRect(0, 0, 100, 20);
    _optionsCard.controls = _crossplayBtn;

    // Footer: what happens now, and the one button that matters
    _footTitle = make_label(@"", [NSFont systemFontOfSize:13.5 weight:NSFontWeightSemibold], [NSColor labelColor]);
    _footTitle.lineBreakMode = NSLineBreakByTruncatingTail;
    _footText = make_wrapping_label([NSFont systemFontOfSize:12], [NSColor secondaryLabelColor]);
    _bar = [[NSProgressIndicator alloc] initWithFrame:NSZeroRect];
    _bar.style = NSProgressIndicatorStyleBar;
    _bar.indeterminate = NO;
    _bar.minValue = 0;
    _bar.maxValue = 1;
    _mainBtn = [self button:@"" action:@selector(onMain:)];
    _mainBtn.font = [NSFont systemFontOfSize:14 weight:NSFontWeightSemibold];
    _sideBtn = [self button:@"Show in Finder" action:@selector(onShowInFinder:)];
    _detailsBtn = [self button:@"Show Details" action:@selector(onToggleDetails:)];
    _detailsBtn.bordered = NO;
    _detailsBtn.font = [NSFont systemFontOfSize:11.5];
    _detailsBtn.alignment = NSTextAlignmentLeft;

    _logScroll = [[NSScrollView alloc] initWithFrame:NSMakeRect(0, 0, kWidth - 2 * kMargin, 170)];
    _logScroll.hasVerticalScroller = YES;
    _logScroll.borderType = NSNoBorder;
    _logScroll.hidden = YES;
    _log = [[NSTextView alloc] initWithFrame:_logScroll.bounds];
    _log.editable = NO;
    _log.richText = NO;
    _log.backgroundColor = [NSColor colorWithWhite:0.0 alpha:1.0];
    _log.textContainerInset = NSMakeSize(8, 8);
    _log.autoresizingMask = NSViewWidthSizable;
    [_log unregisterDraggedTypes];  // drops belong to the window
    _logScroll.documentView = _log;

    for (NSView *v in @[ _icon, _heading, _subheading, _gameCard, _toolsCard, _optionsCard, _footTitle, _footText,
                         _bar, _mainBtn, _sideBtn, _detailsBtn, _logScroll ]) {
        [_root addSubview:v];
    }
}

// Shows the current state everywhere and fits the window to it.
- (void)refresh {
    const BOOL building = _phase == PhaseBuilding;
    const BOOL gameOK = _gameCard.status == StatusGood, toolsOK = _toolsCard.status == StatusGood;

    _dropLabel.stringValue = gameOK ? @"Drop another copy here to use it instead"
                                    : @"Drop your Call of Duty Black Ops III folder here";
    _chooseBtn.enabled = !building;
    _crossplayBtn.enabled = !building;
    _toolsCard.controls.hidden = toolsOK || (_toolsCard.status == StatusBusy && !_installStarted);
    _installBtn.title = _installStarted ? @"Open the Installer Again" : @"Install Command Line Tools";

    _bar.hidden = !building;
    _sideBtn.hidden = _phase != PhaseDone;
    _detailsBtn.hidden = !_log.string.length;
    _detailsBtn.title = _logScroll.hidden ? @"Show Details" : @"Hide Details";
    _mainBtn.enabled = building ? !_stopped : _phase == PhaseDone || (gameOK && toolsOK);
    _mainBtn.keyEquivalent = building ? @"" : @"\r";
    _mainBtn.bezelColor = building ? nil : amber();
    _footTitle.textColor = [NSColor labelColor];
    switch (_phase) {
        case PhaseReady:
            _mainBtn.title = @"Build";
            _footTitle.stringValue = gameOK && toolsOK ? @"Ready to build" : @"Almost there";
            _footText.stringValue =
                  !gameOK && _gameCard.status != StatusBusy ? @"Show the Builder where your game is."
                : !toolsOK && _toolsCard.status != StatusBusy ? @"Install Apple's free developer tools. Nothing else is needed."
                : !gameOK || !toolsOK ? @"Checking…"
                : @"Takes a few minutes and 3 GB of free space while it works. BO3 Mac goes in your Applications folder.";
            break;
        case PhaseBuilding:
            _mainBtn.title = @"Stop";
            break;  // the build's own messages
        case PhaseDone:
            _mainBtn.title = @"Play";
            _footTitle.stringValue = @"BO3 Mac is ready";
            _footTitle.textColor = [NSColor systemGreenColor];
            _footText.stringValue = [NSString stringWithFormat:@"Open Steam first to play online. Installed in %@.",
                                     _builtApp.stringByDeletingLastPathComponent.stringByAbbreviatingWithTildeInPath];
            break;
        case PhaseFailed:
            _mainBtn.title = @"Try Again";
            _footTitle.stringValue = _stopped ? @"Stopped" : @"The build did not finish";
            _footTitle.textColor = [NSColor systemOrangeColor];
            _footText.stringValue = _stopped ? @"Building again continues where it left off." : _failure;
            break;
    }
    [self layout];
}

- (void)layout {
    const CGFloat w = kWidth - 2 * kMargin;
    _icon.frame = NSMakeRect(kMargin - 4, 8, 60, 60);
    _heading.frame = NSMakeRect(kMargin + 68, 12, w - 68, 30);
    _subheading.frame = NSMakeRect(kMargin + 69, 44, w - 69, 18);

    CGFloat y = 84;
    for (CardView *card in @[ _gameCard, _toolsCard, _optionsCard ]) {
        CGFloat h = [card layoutForWidth:w];
        card.frame = NSMakeRect(kMargin, y, w, h);
        y += h + 12;
    }
    const CGFloat zoneW = NSWidth(_dropZone.frame);
    _dropLabel.frame = NSMakeRect(16, 17, zoneW - 130, 18);
    _chooseBtn.frame = NSMakeRect(zoneW - 106, 12, 96, 28);

    y += 6;
    const CGFloat mainW = 128, sideW = _sideBtn.hidden ? 0 : 132;
    const CGFloat textW = w - mainW - sideW - 16;
    _mainBtn.frame = NSMakeRect(kMargin + w - mainW, y + 2, mainW, 34);
    _sideBtn.frame = NSMakeRect(kMargin + w - mainW - sideW, y + 2, 126, 34);
    _footTitle.frame = NSMakeRect(kMargin, y, textW, 20);
    CGFloat footH = text_height(_footText, textW);
    _footText.frame = NSMakeRect(kMargin, y + 22, textW, footH);
    y += std::max<CGFloat>(22 + footH, 38) + 8;
    if (!_bar.hidden) {
        _bar.frame = NSMakeRect(kMargin, y, w, 12);
        y += 22;
    }
    if (!_detailsBtn.hidden) {
        _detailsBtn.frame = NSMakeRect(kMargin, y, 100, 18);
        y += 24;
    }
    if (!_logScroll.hidden) {
        _logScroll.frame = NSMakeRect(kMargin, y, w, 170);
        y += 178;
    }
    y += 10;

    // The title bar stays where it is; the window grows and shrinks at the bottom.
    NSRect old = _win.frame;
    NSRect frame = [_win frameRectForContentRect:NSMakeRect(0, 0, kWidth, y)];
    frame.origin = NSMakePoint(NSMinX(old), NSMaxY(old) - NSHeight(frame));
    if (!NSEqualRects(old, frame)) [_win setFrame:frame display:YES];
}

- (void)appendLog:(NSString *)line {
    BOOL first = !_log.string.length;
    NSDictionary *attrs = @{ NSFontAttributeName : [NSFont monospacedSystemFontOfSize:11 weight:NSFontWeightRegular],
                             NSForegroundColorAttributeName : [NSColor secondaryLabelColor] };
    [_log.textStorage appendAttributedString:[[NSAttributedString alloc] initWithString:[line stringByAppendingString:@"\n"]
                                                                            attributes:attrs]];
    [_log scrollRangeToVisible:NSMakeRange(_log.string.length, 0)];
    if (first) [self refresh];
}

// ---- The game

- (void)chooseGame:(NSString *)path {
    std::string chosen = path.fileSystemRepresentation;
    std::string dir = bo3::resolve_game_dir(chosen);
    if (!dir.empty()) {
        [self checkGame:dir];
        return;
    }
    _gameCheck++;
    _gameDir.clear();
    _builtApp = nil;
    _phase = PhaseReady;
    [_gameCard setStatus:StatusBad
                    text:bo3::is_windows_copy(chosen)
        ? @"This is the Windows version. The Mac app is made from the macOS version: in Steam on a Mac, install "
          @"Call of Duty: Black Ops III and choose that folder."
        : @"Black Ops III is not in there. Choose the “Call of Duty Black Ops III” folder from your Steam library: "
          @"the one that holds CoDBlkOps3.app."];
    [self refresh];
}

- (void)checkGame:(const std::string &)dir {
    const NSUInteger check = ++_gameCheck;
    const std::string folder = dir;
    _gameDir.clear();
    _builtApp = nil;
    _phase = PhaseReady;
    [_gameCard setStatus:StatusBusy text:@"Checking the game’s files…"];
    [self refresh];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        std::string sha = sha256_file(folder + "/" + bo3::kGameExe);
        dispatch_async(dispatch_get_main_queue(), ^{
            if (check != self->_gameCheck) return;
            if (sha == BO3_STOCK_SHA256) {
                self->_gameDir = folder;
                [[NSUserDefaults standardUserDefaults] setObject:ns(folder) forKey:kSavedGameKey];
                [self->_gameCard setStatus:StatusGood text:ns(folder).stringByAbbreviatingWithTildeInPath];
            } else if (sha.empty()) {
                [self->_gameCard setStatus:StatusBad
                                      text:@"The game’s files could not be read. If macOS asked for access to the folder, "
                                           @"allow it, then choose the folder again."];
            } else {
                [self->_gameCard setStatus:StatusBad
                                      text:@"This copy is modified or not up to date. In Steam, open the game’s Properties, "
                                           @"Installed Files, and choose “Verify integrity of game files”. Then choose it here again."];
            }
            [self refresh];
        });
    });
}

- (void)onChoose:(id)sender {
    (void)sender;
    NSOpenPanel *panel = [NSOpenPanel openPanel];
    panel.canChooseDirectories = YES;
    panel.canChooseFiles = YES;
    panel.allowsMultipleSelection = NO;
    panel.message = @"Choose your “Call of Duty Black Ops III” folder";
    panel.prompt = @"Choose";
    if ([panel runModal] == NSModalResponseOK && panel.URL.path) [self chooseGame:panel.URL.path];
}

// ---- Apple's developer tools

- (void)checkTools {
    if (_checkingTools || _phase == PhaseBuilding) return;
    _checkingTools = YES;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        NSString *description = nil;
        NSString *dir = find_developer_dir(&description);
        dispatch_async(dispatch_get_main_queue(), ^{
            self->_checkingTools = NO;
            if (self->_phase == PhaseBuilding) return;
            self->_developerDir = dir;
            // Apple's installer takes a while; after half an hour, assume it was closed.
            if (dir || (self->_installStarted && -self->_installStarted.timeIntervalSinceNow > 1800)) {
                self->_installStarted = nil;
                [self->_toolsTimer invalidate];
                self->_toolsTimer = nil;
            }
            if (dir) {
                [self->_toolsCard setStatus:StatusGood text:description];
            } else if (!self->_installStarted) {
                [self->_toolsCard setStatus:StatusBad
                                       text:@"Needed once, to compile your game. Free from Apple, about 1 GB. "
                                            @"The full Xcode is not required."];
            }
            [self refresh];
        });
    });
}

- (void)onInstallTools:(id)sender {
    (void)sender;
    _installStarted = [NSDate date];
    [_toolsCard setStatus:StatusBusy text:@"Follow Apple’s installer window. The Builder continues by itself when it is done."];
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^{
        run_tool(@"/usr/bin/xcode-select", @[ @"--install" ], nil);
    });
    if (!_toolsTimer) {
        _toolsTimer = [NSTimer scheduledTimerWithTimeInterval:5 target:self selector:@selector(checkTools) userInfo:nil repeats:YES];
    }
    [self refresh];
}

// ---- The build

- (void)startBuild {
    NSString *script = [[NSBundle mainBundle].resourcePath stringByAppendingPathComponent:@"kit/tools/build_game.py"];
    NSString *work = ns(bo3::home_dir() + "/Library/Caches/BO3 Mac Builder");
    NSMutableArray<NSString *> *args = [@[ @"-B", script, @"--events", @"--discard-work",
                                           @"--game-dir", ns(_gameDir), @"--work-dir", work ] mutableCopy];
    _builtCrossplay = _crossplayBtn.state;
    if (_builtCrossplay != NSControlStateValueOn) [args addObject:@"--no-crossplay"];

    NSMutableDictionary *env = [[NSProcessInfo processInfo].environment mutableCopy];
    env[@"DEVELOPER_DIR"] = _developerDir;
    NSPipe *output = [NSPipe pipe];
    _taskInput = [NSPipe pipe];
    _task = [[NSTask alloc] init];
    _task.executableURL = [NSURL fileURLWithPath:@"/usr/bin/python3"];
    _task.arguments = args;
    _task.environment = env;
    _task.standardInput = _taskInput;
    _task.standardOutput = output;
    _task.standardError = output;

    _phase = PhaseBuilding;
    _failure = nil;
    _builtApp = nil;
    _stopped = NO;
    _secondsLeft = -1;
    _buildStarted = [NSDate date];
    _log.string = @"";
    _bar.doubleValue = 0;
    _footTitle.stringValue = @"Starting…";
    [self updateClock];

    NSError *error = nil;
    if (![_task launchAndReturnError:&error]) {
        _failure = error.localizedDescription ?: @"The build could not start.";
        [self finishBuild];
        return;
    }
    _activity = [[NSProcessInfo processInfo] beginActivityWithOptions:NSActivityUserInitiated reason:@"Building BO3 Mac"];
    _clock = [NSTimer scheduledTimerWithTimeInterval:1 target:self selector:@selector(updateClock) userInfo:nil repeats:YES];
    [self refresh];

    NSTask *task = _task;
    NSFileHandle *reader = output.fileHandleForReading;
    dispatch_async(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), ^{
        std::string pending;
        for (NSData *data = reader.availableData; data.length; data = reader.availableData) {
            pending.append((const char *)data.bytes, data.length);
            for (size_t nl; (nl = pending.find('\n')) != std::string::npos; pending.erase(0, nl + 1)) {
                NSString *line = ns(pending.substr(0, nl));
                dispatch_async(dispatch_get_main_queue(), ^{ [self handleLine:line]; });
            }
        }
        [task waitUntilExit];
        const int code = task.terminationStatus;
        dispatch_async(dispatch_get_main_queue(), ^{
            if (!self->_builtApp && !self->_failure) {
                self->_failure = [NSString stringWithFormat:@"The build ended unexpectedly (code %d).", code];
            }
            [self finishBuild];
        });
    });
}

// One line from build_game.py: an "@@" event, or plain output of a tool.
- (void)handleLine:(NSString *)line {
    NSDictionary *event = nil;
    if ([line hasPrefix:@"@@"]) {
        id json = [NSJSONSerialization JSONObjectWithData:[[line substringFromIndex:2] dataUsingEncoding:NSUTF8StringEncoding]
                                                  options:0 error:nil];
        if ([json isKindOfClass:[NSDictionary class]]) event = json;
    }
    if (!event) {
        [self appendLog:line];
        return;
    }
    NSString *kind = event[@"event"], *text = event[@"text"];
    if ([kind isEqualToString:@"step"] || [kind isEqualToString:@"progress"]) {
        _footTitle.stringValue = text;
        _bar.doubleValue = [event[@"fraction"] doubleValue];
        NSNumber *left = event[@"seconds_left"];
        _secondsLeft = [left isKindOfClass:[NSNumber class]] ? left.integerValue : -1;
        [self updateClock];
        if ([kind isEqualToString:@"step"]) [self appendLog:text];
    } else if ([kind isEqualToString:@"done"]) {
        _builtApp = event[@"app"];
        [self appendLog:text];
    } else if ([kind isEqualToString:@"error"]) {
        NSArray<NSString *> *lines = [text componentsSeparatedByString:@"\n"];
        // The first two lines are for the player, anything after them is for a bug report.
        _failure = [[lines subarrayWithRange:NSMakeRange(0, MIN(lines.count, 2u))] componentsJoinedByString:@" "];
        [self appendLog:text];
    } else {
        [self appendLog:text];
    }
}

- (void)updateClock {
    if (_phase != PhaseBuilding || _stopped) return;
    const NSInteger s = (NSInteger)-_buildStarted.timeIntervalSinceNow;
    NSString *elapsed = [NSString stringWithFormat:@"%ld:%02ld", (long)(s / 60), (long)(s % 60)];
    NSString *left = _secondsLeft < 0 ? @""
        : _secondsLeft < 60 ? @" · less than a minute left in this step"
        : [NSString stringWithFormat:@" · about %ld min left in this step", (long)((_secondsLeft + 30) / 60)];
    _footText.stringValue = [elapsed stringByAppendingString:left];
}

- (void)stopBuild {
    _stopped = YES;
    _footTitle.stringValue = @"Stopping…";
    _footText.stringValue = @"";
    [_task terminate];
    [_taskInput.fileHandleForWriting closeFile];
}

- (void)finishBuild {
    [_clock invalidate];
    _clock = nil;
    if (_activity) [[NSProcessInfo processInfo] endActivity:_activity];
    _activity = nil;
    _task = nil;
    _taskInput = nil;
    _phase = _builtApp ? PhaseDone : PhaseFailed;
    if (_phase == PhaseFailed && !_stopped) _logScroll.hidden = !_log.string.length;
    [self refresh];
    if (!_stopped && !NSApp.active) [NSApp requestUserAttention:NSInformationalRequest];
}

// ---- Buttons

- (void)onMain:(id)sender {
    (void)sender;
    switch (_phase) {
        case PhaseBuilding: [self stopBuild]; [self refresh]; break;
        case PhaseDone:     [[NSWorkspace sharedWorkspace] openURL:[NSURL fileURLWithPath:_builtApp]]; break;
        default:            [self startBuild]; break;
    }
}

// Offers Play only while the finished app matches the choice on screen.
- (void)onCrossplay:(id)sender {
    (void)sender;
    if (!_builtApp || _phase == PhaseBuilding) return;
    _phase = _crossplayBtn.state == _builtCrossplay ? PhaseDone : PhaseReady;
    [self refresh];
}

- (void)onShowInFinder:(id)sender {
    (void)sender;
    [[NSWorkspace sharedWorkspace] activateFileViewerSelectingURLs:@[ [NSURL fileURLWithPath:_builtApp] ]];
}

- (void)onToggleDetails:(id)sender {
    (void)sender;
    _logScroll.hidden = !_logScroll.hidden;
    [self refresh];
}

// ---- App lifecycle

- (void)buildMenu {
    NSMenu *bar = [[NSMenu alloc] init];
    NSMenu *app = [[NSMenu alloc] initWithTitle:@"BO3 Mac Builder"];
    [app addItemWithTitle:@"About BO3 Mac Builder" action:@selector(orderFrontStandardAboutPanel:) keyEquivalent:@""];
    [app addItem:[NSMenuItem separatorItem]];
    [app addItemWithTitle:@"Hide BO3 Mac Builder" action:@selector(hide:) keyEquivalent:@"h"];
    [app addItemWithTitle:@"Quit BO3 Mac Builder" action:@selector(terminate:) keyEquivalent:@"q"];
    NSMenu *edit = [[NSMenu alloc] initWithTitle:@"Edit"];  // copying from the details needs these
    [edit addItemWithTitle:@"Copy" action:@selector(copy:) keyEquivalent:@"c"];
    [edit addItemWithTitle:@"Select All" action:@selector(selectAll:) keyEquivalent:@"a"];
    for (NSMenu *menu in @[ app, edit ]) {
        NSMenuItem *item = [[NSMenuItem alloc] initWithTitle:menu.title action:nil keyEquivalent:@""];
        item.submenu = menu;
        [bar addItem:item];
    }
    [NSApp setMainMenu:bar];
}

- (void)applicationDidFinishLaunching:(NSNotification *)note {
    (void)note;
    [self buildMenu];
    [self buildWindow];
    [_toolsCard setStatus:StatusBusy text:@"Looking for Apple’s developer tools…"];

    NSString *saved = [[NSUserDefaults standardUserDefaults] stringForKey:kSavedGameKey];
    std::string dir = bo3::autodetect_game_dir(saved ? saved.fileSystemRepresentation : "");
    if (dir.empty()) {
        [_gameCard setStatus:StatusNone text:@"Not found in your Steam libraries. If it is somewhere else, show the Builder where."];
        [self refresh];
    } else {
        [self checkGame:dir];
    }
    [self checkTools];

    [_win center];
    [_win makeKeyAndOrderFront:nil];
    [NSApp activateIgnoringOtherApps:YES];
}

- (void)applicationDidBecomeActive:(NSNotification *)note {
    (void)note;
    // Back from Apple's installer, Software Update or Xcode's license window.
    if (_win && _toolsCard.status != StatusGood) [self checkTools];
}

- (NSApplicationTerminateReply)applicationShouldTerminate:(NSApplication *)sender {
    (void)sender;
    if (_phase != PhaseBuilding) return NSTerminateNow;
    NSAlert *alert = [[NSAlert alloc] init];
    alert.messageText = @"Stop building BO3 Mac?";
    alert.informativeText = @"Building again later continues where it left off.";
    [alert addButtonWithTitle:@"Keep Building"];
    [alert addButtonWithTitle:@"Stop and Quit"];
    if ([alert runModal] != NSAlertSecondButtonReturn) return NSTerminateCancel;
    if (_phase == PhaseBuilding) [self stopBuild];
    return NSTerminateNow;
}

- (BOOL)windowShouldClose:(NSWindow *)sender {
    (void)sender;
    [NSApp terminate:nil];
    return NO;
}

@end

int main() {
    @autoreleasepool {
        NSApplication *app = [NSApplication sharedApplication];
        [app setActivationPolicy:NSApplicationActivationPolicyRegular];
        static BuilderDelegate *delegate = [[BuilderDelegate alloc] init];
        app.delegate = delegate;
        [app run];
    }
    return 0;
}
