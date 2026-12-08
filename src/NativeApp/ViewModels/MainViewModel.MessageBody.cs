using WechatMemory.NativeApp.Models;
using WechatMemory.NativeApp.Services;

namespace WechatMemory.NativeApp.ViewModels;

public partial class MainViewModel
{
    public bool HasMessageBodyCapability => _workerCapabilities.Contains("message_body_chunks");

    public async Task<MessageBodyChunk?> ReadMessageBodyAsync(ChatMessage message, string field, int offset = 0)
    {
        if (!CanWork || !HasMessageBodyCapability || SourceSessionId is null ||
            !Messages.Any(item => ReferenceEquals(item, message))) return null;
        MessageBodyChunk? result = null;
        await RunAsync(async () =>
        {
            var worker = _worker!;
            string source = CurrentSource, session = SourceSessionId!;
            long epoch = _sourceEpoch;
            var candidate = await new MessageBodyWorkflow().ReadAsync(worker, source, session, message, field, offset);
            if (_closing || epoch != _sourceEpoch || !ReferenceEquals(worker, _worker) || session != SourceSessionId ||
                !Messages.Any(item => ReferenceEquals(item, message)))
                throw new WorkerException("SOURCE_CHANGED", "消息列表已变化，未显示过期的正文分段。");
            result = candidate;
            Status = "已读取正文分段；导出始终保留完整内容。";
        }, "正在读取完整正文分段…");
        return result;
    }
}
