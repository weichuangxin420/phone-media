// Phone Media iPhone 输入桥：Classic Bluetooth HID；只接收当前 USB 手机的蓝牙地址。
// stdin/stdout 为有界 JSON Lines；没有网络监听，也不改变系统蓝牙名称或电源。
#import <Foundation/Foundation.h>
#import <IOBluetooth/IOBluetooth.h>
#import <CoreBluetooth/CoreBluetooth.h>
#include <signal.h>
#include <unistd.h>

static void emit(NSDictionary *object) {
    NSData *data = [NSJSONSerialization dataWithJSONObject:object options:0 error:nil];
    if (data && data.length < 4096) {
        fwrite(data.bytes, 1, data.length, stdout);
        fputc('\n', stdout);
        fflush(stdout);
    }
}

static NSString *addressKey(NSString *value) {
    return [[[value ?: @"" stringByReplacingOccurrencesOfString:@":" withString:@""]
             stringByReplacingOccurrencesOfString:@"-" withString:@""] uppercaseString];
}

@interface HIDBridge : NSObject <IOBluetoothL2CAPChannelDelegate>
@property(nonatomic, copy) NSString *targetAddress;
@property(nonatomic, copy) NSString *hostName;
@property(nonatomic, strong) IOBluetoothDevice *target;
@property(nonatomic, strong) IOBluetoothSDPServiceRecord *record;
@property(nonatomic, strong) IOBluetoothUserNotification *controlNotification;
@property(nonatomic, strong) IOBluetoothUserNotification *interruptNotification;
@property(nonatomic, strong) IOBluetoothL2CAPChannel *control;
@property(nonatomic, strong) IOBluetoothL2CAPChannel *interrupt;
@property(nonatomic, strong) NSTimer *timer;
@property(nonatomic, strong) NSData *lastTouch;
@property(nonatomic, copy) NSString *lastState;
@property(nonatomic) NSTimeInterval nextConnect;
@property(nonatomic) BOOL stopped;
@property(nonatomic) BOOL suspended;
@property(nonatomic) BOOL controlOpen;
@property(nonatomic) BOOL interruptOpen;
- (BOOL)start:(NSString *)servicePath;
- (void)stop;
- (void)request:(NSDictionary *)request;
@end

@implementation HIDBridge
- (BOOL)ready {
    return !self.stopped && !self.suspended && self.controlOpen && self.interruptOpen
        && self.target.isPaired;
}
- (BOOL)owns:(IOBluetoothL2CAPChannel *)channel {
    return [addressKey(channel.device.addressString) isEqual:self.targetAddress];
}
- (void)state:(NSString *)phase message:(NSString *)message {
    NSString *key = [NSString stringWithFormat:@"%@|%@|%d|%d", phase, message, self.controlOpen, self.interruptOpen];
    if ([self.lastState isEqual:key]) return;
    self.lastState = key;
    emit(@{@"event":@"state", @"phase":phase, @"ready":@([self ready]),
           @"message":message, @"hostName":self.hostName ?: @"本机",
           @"controlOpen":@(self.controlOpen), @"interruptOpen":@(self.interruptOpen)});
}
- (BOOL)start:(NSString *)servicePath {
    NSString *address = NSProcessInfo.processInfo.environment[@"PMD_HID_DEVICE_ADDRESS"];
    self.targetAddress = addressKey(address);
    NSRegularExpression *pattern = [NSRegularExpression regularExpressionWithPattern:@"^[0-9A-F]{12}$" options:0 error:nil];
    if ([pattern numberOfMatchesInString:self.targetAddress options:0 range:NSMakeRange(0,self.targetAddress.length)] != 1
        || [self.targetAddress isEqual:@"000000000000"]) {
        [self state:@"error" message:@"无法确认所选 iPhone 的蓝牙地址，已拒绝启动控制。"];
        return NO;
    }
    IOBluetoothHostController *host = IOBluetoothHostController.defaultController;
    self.hostName = host.nameAsString ?: @"本机";
    if (!host || host.powerState != 1) {
        [self state:@"error" message:@"请先在 Mac 系统设置中打开蓝牙。"];
        return NO;
    }
    self.target = [IOBluetoothDevice deviceWithAddressString:address];
    NSDictionary *service = [NSDictionary dictionaryWithContentsOfFile:servicePath];
    self.record = service ? [IOBluetoothSDPServiceRecord publishedServiceRecordWithDictionary:service] : nil;
    if (!self.record) {
        [self state:@"error" message:@"蓝牙输入服务发布失败，请检查 Mac 蓝牙权限后重试。"];
        return NO;
    }
    self.controlNotification = [IOBluetoothL2CAPChannel registerForChannelOpenNotifications:self
        selector:@selector(incoming:channel:) withPSM:0x11 direction:kIOBluetoothUserNotificationChannelDirectionIncoming];
    self.interruptNotification = [IOBluetoothL2CAPChannel registerForChannelOpenNotifications:self
        selector:@selector(incoming:channel:) withPSM:0x13 direction:kIOBluetoothUserNotificationChannelDirectionIncoming];
    if (!self.controlNotification || !self.interruptNotification) {
        [self state:@"error" message:@"无法监听蓝牙输入连接。"];
        return NO;
    }
    self.lastTouch = [NSData dataWithBytes:(uint8_t[]){0xA1,3,0x12,0,0,0} length:6];
    self.timer = [NSTimer scheduledTimerWithTimeInterval:1 target:self selector:@selector(tick:) userInfo:nil repeats:YES];
    [self tick:nil];
    return YES;
}
- (void)tick:(NSTimer *)timer {
    if (self.stopped) return;
    if ([self ready]) {
        [self state:@"connected" message:@"蓝牙控制已连接。"];
        return;
    }
    if (!self.target.isPaired) {
        [self state:@"pairing" message:@"请在 iPhone 的辅助触控 → 设备 → 蓝牙设备中选择本机并完成配对。"];
        return;
    }
    [self state:@"connecting" message:@"正在连接已配对 iPhone 的蓝牙输入通道…"];
    if (NSDate.timeIntervalSinceReferenceDate < self.nextConnect) return;
    self.nextConnect = NSDate.timeIntervalSinceReferenceDate + 5;
    if (!self.control) {
        IOBluetoothL2CAPChannel *channel = nil;
        IOReturn result = [self.target openL2CAPChannelAsync:&channel withPSM:0x11 delegate:self];
        if (result == kIOReturnSuccess) self.control = channel;
    } else if (self.controlOpen && !self.interrupt) {
        IOBluetoothL2CAPChannel *channel = nil;
        IOReturn result = [self.target openL2CAPChannelAsync:&channel withPSM:0x13 delegate:self];
        if (result == kIOReturnSuccess) self.interrupt = channel;
    }
}
- (void)incoming:(IOBluetoothUserNotification *)notification channel:(IOBluetoothL2CAPChannel *)channel {
    // 不接管、不关闭其他键鼠/手机的通道。
    if (self.stopped || ![self owns:channel]) return;
    if (channel.PSM == 0x11) {
        if (self.control && self.control != channel) [self.control closeChannel];
        self.control = channel;
        self.controlOpen = YES;
    } else if (channel.PSM == 0x13) {
        if (self.interrupt && self.interrupt != channel) [self.interrupt closeChannel];
        self.interrupt = channel;
        self.interruptOpen = YES;
    } else return;
    [channel setDelegate:self];
    self.suspended = NO;
    [self tick:nil];
}
- (void)l2capChannelOpenComplete:(IOBluetoothL2CAPChannel *)channel status:(IOReturn)status {
    if (![self owns:channel] || self.stopped) return;
    if (status != kIOReturnSuccess) {
        if (channel == self.control) { self.control = nil; self.controlOpen = NO; }
        if (channel == self.interrupt) { self.interrupt = nil; self.interruptOpen = NO; }
        return;
    }
    if (channel == self.control) self.controlOpen = YES;
    if (channel == self.interrupt) self.interruptOpen = YES;
    self.suspended = NO;
    self.nextConnect = 0;
    [self tick:nil];
}
- (void)l2capChannelClosed:(IOBluetoothL2CAPChannel *)channel {
    if (channel == self.control) { self.control = nil; self.controlOpen = NO; }
    if (channel == self.interrupt) { self.interrupt = nil; self.interruptOpen = NO; }
    self.suspended = NO;
    if (!self.stopped) [self tick:nil];
}
- (void)reply:(IOBluetoothL2CAPChannel *)channel data:(NSData *)data {
    // 这些控制应答最多 10 字节，不持有来自框架的临时缓冲区。
    if (channel == self.control && self.controlOpen && data.length <= 16) [channel writeSync:(void *)data.bytes length:(UInt16)data.length];
}
- (void)handshake:(IOBluetoothL2CAPChannel *)channel result:(uint8_t)result {
    [self reply:channel data:[NSData dataWithBytes:&result length:1]];
}
- (void)l2capChannelData:(IOBluetoothL2CAPChannel *)channel data:(void *)dataPointer length:(size_t)length {
    if (self.stopped || channel != self.control || length < 1 || length > 1024) return;
    const uint8_t *data = dataPointer;
    uint8_t transaction = data[0] & 0xF0;
    switch (transaction) {
        case 0x10: // HID_CONTROL，无 handshake 应答。
            if ((data[0] & 15) == 3) self.suspended = YES;
            if ((data[0] & 15) == 4) self.suspended = NO;
            if ((data[0] & 15) == 5) { [self.control closeChannel]; [self.interrupt closeChannel]; }
            break;
        case 0x40: { // GET_REPORT
            if (length < 2) { [self handshake:channel result:4]; break; }
            uint8_t report = data[1], type = data[0] & 3;
            NSData *answer = nil;
            if (type == 3 && report == 3) answer = [NSData dataWithBytes:(uint8_t[]){0xA3,3,1} length:3];
            else if (type == 1 && report == 3) answer = self.lastTouch;
            else if (type == 1 && report == 1) answer = [NSData dataWithBytes:(uint8_t[]){0xA1,1,0,0,0,0,0,0,0,0} length:10];
            else if (type == 1 && report == 2) answer = [NSData dataWithBytes:(uint8_t[]){0xA1,2,0,0,0,0,0} length:7];
            else if (type == 1 && report == 4) answer = [NSData dataWithBytes:(uint8_t[]){0xA1,4,0,0} length:4];
            if (answer) [self reply:channel data:answer]; else [self handshake:channel result:2];
            break;
        }
        case 0x50: // SET_REPORT（键盘 LED 等输出）
        case 0x70: // SET_PROTOCOL
        case 0x90: // SET_IDLE
            [self handshake:channel result:0]; break;
        case 0x60: [self reply:channel data:[NSData dataWithBytes:(uint8_t[]){0xA0,1} length:2]]; break;
        case 0x80: [self reply:channel data:[NSData dataWithBytes:(uint8_t[]){0xA0,0} length:2]]; break;
        default: [self handshake:channel result:3]; break;
    }
}
- (void)request:(NSDictionary *)request {
    id requestID = request[@"id"];
    if (![requestID isKindOfClass:NSNumber.class]) return;
    NSString *operation = request[@"op"];
    if ([operation isEqual:@"stop"]) {
        [self stop]; emit(@{@"id":requestID,@"ok":@YES}); exit(0);
    }
    NSArray *values = request[@"data"];
    BOOL valid = [operation isEqual:@"report"] && [values isKindOfClass:NSArray.class]
        && values.count >= 4 && values.count <= 10;
    uint8_t bytes[10] = {0};
    for (NSUInteger i=0; valid && i<values.count; i++) {
        NSNumber *value = values[i];
        valid = [value isKindOfClass:NSNumber.class] && CFGetTypeID((__bridge CFTypeRef)value) != CFBooleanGetTypeID()
            && value.doubleValue == value.intValue && value.intValue >= 0 && value.intValue <= 255;
        if (valid) bytes[i] = value.unsignedCharValue;
    }
    valid = valid && bytes[0] == 0xA1 && ((bytes[1]==1 && values.count==10)
        || (bytes[1]==2 && values.count==7) || (bytes[1]==3 && values.count==6) || (bytes[1]==4 && values.count==4));
    if (!valid) { emit(@{@"id":requestID,@"ok":@NO,@"message":@"蓝牙输入格式不正确。"}); return; }
    if (![self ready]) { emit(@{@"id":requestID,@"ok":@NO,@"message":@"蓝牙控制尚未连接，请先完成配对。"}); return; }
    IOReturn result = [self.interrupt writeSync:bytes length:(UInt16)values.count];
    if (result == kIOReturnSuccess && bytes[1] == 3) self.lastTouch = [NSData dataWithBytes:bytes length:6];
    emit(result == kIOReturnSuccess ? @{@"id":requestID,@"ok":@YES}
         : @{@"id":requestID,@"ok":@NO,@"message":@"蓝牙输入发送失败，请重新连接控制。"});
}
- (void)stop {
    if (self.stopped) return;
    if ([self ready]) {
        uint8_t release[] = {0xA1,3,0x12,0,0,0};
        [self.interrupt writeSync:release length:sizeof(release)];
        uint8_t keys[] = {0xA1,4,0,0}; [self.interrupt writeSync:keys length:sizeof(keys)];
    }
    self.stopped = YES;
    [self.timer invalidate]; self.timer = nil;
    [self.controlNotification unregister]; [self.interruptNotification unregister];
    [self.control setDelegate:nil]; [self.interrupt setDelegate:nil];
    [self.control closeChannel]; [self.interrupt closeChannel];
    self.control = nil; self.interrupt = nil;
    [self.record removeServiceRecord]; self.record = nil;
}
@end

int main(int argc, const char *argv[]) {
    @autoreleasepool {
        signal(SIGPIPE, SIG_IGN);
        if (argc != 2) { emit(@{@"event":@"state",@"phase":@"error",@"ready":@NO,@"message":@"缺少蓝牙服务配置。"}); return 2; }
        HIDBridge *bridge = [HIDBridge new];
        if (![bridge start:@(argv[1])]) { [bridge stop]; return 1; }
        NSMutableArray *signals = [NSMutableArray array];
        for (NSNumber *number in @[@(SIGTERM),@(SIGINT)]) {
            int signo = number.intValue; signal(signo,SIG_IGN);
            dispatch_source_t source = dispatch_source_create(DISPATCH_SOURCE_TYPE_SIGNAL,signo,0,dispatch_get_main_queue());
            dispatch_source_set_event_handler(source, ^{ [bridge stop]; exit(0); });
            dispatch_resume(source); [signals addObject:source];
        }
        dispatch_async(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED,0), ^{
            @autoreleasepool {
                NSMutableData *buffer = [NSMutableData data]; uint8_t chunk[512]; BOOL overflow = NO;
                ssize_t count;
                while ((count = read(STDIN_FILENO,chunk,sizeof(chunk))) > 0) {
                    for (ssize_t i=0; i<count; i++) {
                        uint8_t byte=chunk[i];
                        if (byte=='\n') {
                            if (!overflow && buffer.length) {
                                id request=[NSJSONSerialization JSONObjectWithData:buffer options:0 error:nil];
                                if ([request isKindOfClass:NSDictionary.class]) {
                                    dispatch_sync(dispatch_get_main_queue(), ^{ [bridge request:request]; });
                                }
                            }
                            [buffer setLength:0]; overflow=NO;
                        } else if (!overflow) {
                            if (buffer.length < 2048) [buffer appendBytes:&byte length:1];
                            else { [buffer setLength:0]; overflow=YES; }
                        }
                    }
                }
                dispatch_async(dispatch_get_main_queue(), ^{ [bridge stop]; exit(0); });
            }
        });
        [NSRunLoop.mainRunLoop run];
        [bridge stop];
    }
    return 0;
}
