import { describe, expect, it } from 'vitest';
import { chatActionTarget, connectorFollowup, driveInventoryRequest, isAppUpdateRequest, isDirectWatchCommand, isIgrisUpdateStatusRequest, isLocalScriptCommand, isWebBlockCommand, planChatTask, selectModelForTask } from './chat-actions';
import type { ModelInfo } from '../types';

const MODELS: ModelInfo[] = [
  { id: 'nomic-embed-text:latest', object: 'model', created: 0, owned_by: 'igris' },
  { id: 'qwen3.5:4b', object: 'model', created: 0, owned_by: 'igris' },
  { id: 'hermes3:8b', object: 'model', created: 0, owned_by: 'igris' },
  { id: 'qwen2.5-coder:7b', object: 'model', created: 0, owned_by: 'igris' },
];

describe('chatActionTarget', () => {
  it('routes local inventory questions and resolves explicitly named Drive paths', () => {
    expect(chatActionTarget('What files are in my Downloads folder and its subfolders?')).toBe('files');
    expect(driveInventoryRequest("Can you see what's in drive?")).toEqual({ path: '', depth: 1 });
    expect(driveInventoryRequest('List files in Google Drive/Projects/Reports including subfolders'))
      .toEqual({ path: 'Projects/Reports', depth: 3 });
    expect(driveInventoryRequest('Find the report in Google Drive and read it')).toBeNull();
  });
  it('routes explicit browser URLs to browser operator', () => {
    expect(chatActionTarget('Open https://example.com')).toBe('browser');
    expect(chatActionTarget('Go to example.com/pricing')).toBe('browser');
    expect(chatActionTarget('Use the browser to inspect localhost:8000')).toBe('browser');
    expect(chatActionTarget('Open YouTube and play lofi music')).toBe('browser');
  });

  it('routes Windows app and desktop phrasing to Windows operator', () => {
    expect(chatActionTarget('open Instagram on the taskbar and go to messages')).toBe('windows');
    expect(chatActionTarget('open Instagram in the browser')).toBe('browser');
    expect(chatActionTarget('Open Notepad and type hello')).toBe('windows');
    expect(chatActionTarget('Launch VS Code')).toBe('windows');
    expect(chatActionTarget('Take a screenshot of the screen')).toBe('windows');
    expect(chatActionTarget('Hey Igris, please open Calculator')).toBe('windows');
    expect(chatActionTarget('On my Windows PC, check open windows')).toBe('windows');
  });

  it('leaves normal questions and research in chat mode', () => {
    expect(chatActionTarget('How do I open Notepad?')).toBeNull();
    expect(chatActionTarget('Research Windows automation')).toBeNull();
  });
});

describe('planChatTask', () => {
  it('routes saved activity watches to chat and targeted edits to the file agent', () => {
    const route = (request: string) => planChatTask(request, {
      actionMode: 'auto', autoSwitch: false, deepResearch: false,
      models: MODELS, currentModel: MODELS[1].id,
    });
    expect(route('Notify me when https://www.youtube.com/@Example uploads a video').application).toBe('Tasks & Reminders');
    expect(route('On Telegram if @example posts an update then update me').targetAgent).toBe('chat');
    expect(route('Ping me if @sample messages me on Telegram').targetAgent).toBe('chat');
    expect(route('List my activity watches').targetAgent).toBe('chat');
    expect(route('Notify me when Alice Example messages me on WhatsApp').targetAgent).toBe('chat');
    expect(route('Pause watching Alice Example on WhatsApp').targetAgent).toBe('chat');
    expect(route('Replace old with new in notes.txt').targetAgent).toBe('files');
    expect(route('Add this line to notes.txt').targetAgent).toBe('files');
    expect(route('Remove this line from notes.txt').targetAgent).toBe('files');
    expect(route('Add a folder named Archive inside Projects').targetAgent).toBe('files');
    expect(route('Remove file old.txt from Projects').targetAgent).toBe('files');
    expect(chatActionTarget('Open YouTube and watch this video')).toBe('browser');
  });

  it('routes plain app update requests and the exact Multifunction.bat path without executing other scripts', () => {
    expect(isAppUpdateRequest('update all apps')).toBe(true);
    expect(isAppUpdateRequest('go to C:\\Users\\Fixture\\Documents\\Attachments\\Scripts\\Multifunction.bat')).toBe(true);
    expect(isAppUpdateRequest('goto "C:\\Users\\Fixture\\Documents\\Attachments\\Scripts\\Multifunction.bat"')).toBe(true);
    expect(isAppUpdateRequest('go to C:\\temp\\other.bat')).toBe(false);
    expect(isAppUpdateRequest('goto "C:\\temp\\other.bat"')).toBe(false);
    expect(isAppUpdateRequest('how do I update all apps?')).toBe(false);
    const plan = planChatTask('update all apps', {
      actionMode: 'auto', autoSwitch: true, deepResearch: false,
      models: MODELS, currentModel: MODELS[1].id,
    });
    expect(plan.application).toBe('App Updates');
    expect(plan.targetAgent).toBe('chat');
    expect(isDirectWatchCommand('List my activity watches')).toBe(true);
    expect(isDirectWatchCommand('Notify me when my youtube account uploads a video')).toBe(true);
    expect(isDirectWatchCommand('Stop watching @example')).toBe(true);
    expect(isDirectWatchCommand('Notify me when @newschan posts on Telegram')).toBe(true);
    expect(isDirectWatchCommand('Notify me when @alice messages me on Telegram')).toBe(true);
    expect(isDirectWatchCommand('Notify me when Alice Example messages me on WhatsApp')).toBe(true);
    expect(isDirectWatchCommand('Notify me when Bob Example DMs me on Instagram')).toBe(true);
    expect(isDirectWatchCommand('Pause watching Alice Example on WhatsApp')).toBe(true);
    expect(isDirectWatchCommand('Resume watch abc12345')).toBe(true);
    expect(isDirectWatchCommand("Don't notify me when Alice messages me on WhatsApp")).toBe(false);
    expect(isDirectWatchCommand('Open WhatsApp and message Alice')).toBe(false);
    expect(isDirectWatchCommand('How do I watch @example on Telegram?')).toBe(false);
    expect(isDirectWatchCommand("Don't notify me when the YouTube channel @Example uploads")).toBe(false);
    expect(isDirectWatchCommand('Open YouTube and watch this video')).toBe(false);
    expect(isLocalScriptCommand('List my scripts')).toBe(true);
    expect(isLocalScriptCommand('Show options in Multifunction.bat')).toBe(true);
    expect(isLocalScriptCommand('list my procedures')).toBe(true);
    expect(isLocalScriptCommand('dry run update all apps')).toBe(true);
    expect(isLocalScriptCommand('Can you run Winget updates?')).toBe(true);
    expect(isLocalScriptCommand('dry run linux package updates')).toBe(true);
    expect(isLocalScriptCommand('update linux packages')).toBe(true);
    expect(isLocalScriptCommand("Don't update Linux packages")).toBe(false);
    expect(isLocalScriptCommand('list jobs')).toBe(true);
    expect(isLocalScriptCommand('job status abc12345')).toBe(true);
    expect(isLocalScriptCommand('cancel job abc12345')).toBe(true);
    expect(isLocalScriptCommand('create file "C:\\Temp\\demo.txt" with content "hi"')).toBe(true);
    expect(isLocalScriptCommand('create empty file "C:\\Temp\\empty.txt"')).toBe(true);
    expect(isLocalScriptCommand('create file "C:\\Temp\\empty.txt"')).toBe(true);
    expect(isLocalScriptCommand('add line "x" to "C:\\Temp\\demo.txt"')).toBe(true);
    expect(isLocalScriptCommand('show blocked websites')).toBe(true);
    expect(isLocalScriptCommand('which websites are blocked?')).toBe(true);
    expect(isLocalScriptCommand('Run script safe echo')).toBe(true);
    expect(isLocalScriptCommand("Don't run script Multifunction")).toBe(false);
    expect(isLocalScriptCommand('He said "show blocked websites"')).toBe(false);
    expect(isLocalScriptCommand('How do scripts work?')).toBe(false);
    expect(isAppUpdateRequest('upgrade all my apps')).toBe(true);
    expect(isAppUpdateRequest('update installed apps')).toBe(true);
    expect(isAppUpdateRequest('update my installed apps')).toBe(true);
    expect(isAppUpdateRequest('update all software')).toBe(true);
    expect(isAppUpdateRequest('run Multifunction.bat option 2')).toBe(true);
    expect(isAppUpdateRequest('use Multifunction.bat to update apps')).toBe(true);
    expect(isAppUpdateRequest('update microsoft store apps')).toBe(false);
    expect(isAppUpdateRequest('update all')).toBe(false);
    expect(isAppUpdateRequest('upgrade everything')).toBe(false);
    expect(isAppUpdateRequest('update all apps?')).toBe(false);
    expect(isAppUpdateRequest('can you update all apps?')).toBe(true);
    expect(isLocalScriptCommand('update microsoft store apps')).toBe(true);
    expect(isLocalScriptCommand('check for app updates')).toBe(true);
    expect(isWebBlockCommand('block youtube.com')).toBe(true);
    expect(isWebBlockCommand('block this website')).toBe(true);
    expect(isWebBlockCommand('unblock youtube.com')).toBe(true);
    expect(isWebBlockCommand('use WebBlocker.ps1 to block example.com')).toBe(true);
    expect(isWebBlockCommand("don't block youtube.com")).toBe(false);
    expect(isWebBlockCommand('how do I block a website?')).toBe(false);
    expect(isLocalScriptCommand('block youtube.com')).toBe(true);
    expect(isLocalScriptCommand('find a script to block websites')).toBe(true);
    expect(isLocalScriptCommand('which script updates my apps')).toBe(true);
    expect(isLocalScriptCommand('clean free space')).toBe(true);
    expect(isLocalScriptCommand('download this youtube video https://www.youtube.com/watch?v=dQw4w9WgXcQ')).toBe(true);
    expect(chatActionTarget('block youtube.com')).toBeNull();
    expect(chatActionTarget('unblock youtube.com')).toBeNull();
    expect(chatActionTarget('download this youtube video https://www.youtube.com/watch?v=dQw4w9WgXcQ')).toBeNull();
  });

  it('routes Igris update questions to the local read-only status reply', () => {
    for (const request of [
      'whats update about igris app?',
      'Hey Igris, what\u2019s the latest update?',
      'Any update?',
      'Updates?',
      'Igris desktop app version',
      'status of Igris',
      'What version are you?',
      'What is new in Igris?',
    ]) {
      expect(isIgrisUpdateStatusRequest(request), request).toBe(true);
      expect(isLocalScriptCommand(request), request).toBe(true);
      expect(isAppUpdateRequest(request), request).toBe(false);
    }
    for (const request of [
      'What is the latest Android OS update?',
      'What is the update about WhatsApp?',
      'Any update on it?',
      'Update Igris',
      'check for app updates',
      'run WinGet updates',
      'update Linux packages',
      'Track new updates from Igris on YouTube',
    ]) {
      expect(isIgrisUpdateStatusRequest(request), request).toBe(false);
    }
    expect(planChatTask('whats update about igris app?', {
      actionMode: 'auto', autoSwitch: true, deepResearch: true,
      models: MODELS, currentModel: MODELS[1].id,
    })).toMatchObject({ targetAgent: 'chat', application: 'Igris Status', runResearch: false });
  });

  it('keeps update preferences and explicit reminders in the tool-enabled chat', () => {
    const route = (request: string) => planChatTask(request, {
      actionMode: 'auto', autoSwitch: false, deepResearch: true,
      models: MODELS, currentModel: MODELS[1].id,
    });
    expect(route("Don't update me about Gmail").application).toBe('Tasks & Reminders');
    expect(route('Unmute calendar updates').runResearch).toBe(false);
    expect(route('Remind me about this tomorrow at 9 AM').targetAgent).toBe('chat');
  });
  it('checks connector status and searches synced data independently of model switching', () => {
    const route = (request: string) => planChatTask(request, {
      actionMode: 'auto', autoSwitch: false, deepResearch: false,
      models: MODELS, currentModel: MODELS[1].id,
    }).targetAgent;
    expect(route('Can you access my Gmail?')).toBe('connectors');
    expect(route('Which connectors are attached?')).toBe('connectors');
    expect(route('Check Gmail for invoices')).toBe('research');
    expect(route('What are my latest emails?')).toBe('research');
    expect(route('What is on my calendar today?')).toBe('research');
    expect(route('whats on my calander tommorrow')).toBe('research');
    expect(route('Find my resume in Google Drive')).toBe('research');
    expect(route('Open Gmail')).toBe('windows');
    expect(route('How do I connect my Gmail?')).toBe('chat');
    expect(route("what's in my connectors")).toBe('research');
    expect(route('in drive there is aadhar card of Fixtureant open it and tell number inside it')).toBe('research');
    expect(route('can you see whats in drive')).toBe('research');
    expect(route(connectorFollowup("what's there", 'Can you access my Gmail?'))).toBe('research');
    expect(connectorFollowup('Open YouTube', 'Read Gmail')).toBe('Open YouTube');
    expect(connectorFollowup("what's there", 'Explain Python')).toBe("what's there");
  });

  it('selects Windows Operator and tool-capable model for desktop applications', () => {
    const plan = planChatTask('Open Notepad and write meeting notes', {
      actionMode: 'auto',
      autoSwitch: true,
      deepResearch: false,
      models: MODELS,
      currentModel: 'hermes3:8b',
    });
    expect(plan.targetAgent).toBe('windows');
    expect(plan.action).toBe('windows');
    expect(plan.application).toBe('Notepad');
    expect(plan.model).toBe('qwen3.5:4b');
  });

  it('uses Windows Operator for web app actions', () => {
    const plan = planChatTask('Open github.com and check notifications', {
      actionMode: 'auto',
      autoSwitch: true,
      deepResearch: false,
      models: MODELS,
      currentModel: 'hermes3:8b',
    });
    expect(plan.targetAgent).toBe('windows');
    expect(plan.action).toBe('windows');
    expect(plan.application).toBe('GitHub');
    expect(plan.model).toBe('qwen3.5:4b');
  });

  it('switches to coder model for coding tasks and thinking model for reasoning', () => {
    const codePlan = planChatTask('Debug this Python function ```def f(): pass```', {
      actionMode: 'auto',
      autoSwitch: true,
      deepResearch: false,
      models: MODELS,
      currentModel: 'qwen3.5:4b',
    });
    expect(codePlan.taskKind).toBe('coding');
    expect(codePlan.targetAgent).toBe('chat');
    expect(codePlan.model).toBe('qwen2.5-coder:7b');

    const reasonPlan = planChatTask('Compare microservices vs monolith architecture trade-offs', {
      actionMode: 'auto',
      autoSwitch: true,
      deepResearch: false,
      models: MODELS,
      currentModel: 'hermes3:8b',
    });
    expect(reasonPlan.taskKind).toBe('reasoning');
    expect(reasonPlan.model).toBe('qwen3.5:4b');
  });

  it('routes research queries when autoSwitch is on and excludes embedding models', () => {
    const plan = planChatTask('Deep research on local RAG architectures', {
      actionMode: 'auto',
      autoSwitch: true,
      deepResearch: false,
      models: MODELS,
      currentModel: 'hermes3:8b',
    });
    expect(plan.targetAgent).toBe('research');
    expect(plan.runResearch).toBe(true);
    expect(plan.model).toBe('qwen3.5:4b');

    expect(selectModelForTask('quick_chat', MODELS, 'hermes3:8b')).toBe('qwen3.5:4b');
  });

  it('preserves currentModel when autoSwitch is off', () => {
    const plan = planChatTask('Open Notepad', {
      actionMode: 'auto',
      autoSwitch: false,
      deepResearch: false,
      models: MODELS,
      currentModel: 'qwen3.5:4b',
    });
    expect(plan.action).toBe('windows');
    expect(plan.model).toBe('qwen3.5:4b');
  });

  it('routes complex file and multi-step desktop instructions to Windows Operator', () => {
    expect(chatActionTarget('Create a file named igris_notes.txt and write today summary')).toBe('windows');
    const plan = planChatTask('make a file notes.txt with latest news headlines', {
      actionMode: 'auto',
      autoSwitch: true,
      deepResearch: false,
      models: MODELS,
      currentModel: 'hermes3:8b',
    });
    expect(plan.targetAgent).toBe('windows');
    expect(plan.application).toBe('Files & Desktop');
  });

  it('routes laptop folder browsing and file sharing requests to Files & Share Agent', () => {
    expect(chatActionTarget('See files and folders on my Desktop')).toBe('files');
    expect(chatActionTarget('Send report.pdf to colleague@example.com')).toBe('files');
    expect(chatActionTarget('how many folders are in C:\\Users\\Fixture\\Documents\\Repos\\Igris')).toBe('files');
    expect(chatActionTarget('make it full screen')).toBe('windows');
    expect(chatActionTarget('pause the video')).toBe('windows');
    expect(chatActionTarget('search for bbs story time on yt')).toBe('browser');
    expect(chatActionTarget('click on the search button')).toBe('windows');
    expect(chatActionTarget('what is on my screen')).toBe('windows');
    expect(chatActionTarget('double click on downloads icon')).toBe('windows');

    const plan = planChatTask('Read notes.txt in Documents and send it to friend@example.com', {
      actionMode: 'auto',
      autoSwitch: true,
      deepResearch: false,
      models: MODELS,
      currentModel: 'hermes3:8b',
    });
    expect(plan.targetAgent).toBe('files');
    expect(plan.action).toBe('files');
    expect(plan.application).toBe('Laptop Files');
    expect(plan.model).toBe('qwen3.5:4b');
  });

  it('keeps simple math calculations and normal conversation in Chat unless Calculator UI is explicitly requested', () => {
    expect(chatActionTarget('calculate 9 * 6')).toBeNull();
    expect(chatActionTarget('9 * 6')).toBeNull();
    expect(chatActionTarget('calculate 25 * 14 without opening calculator')).toBeNull();
    expect(chatActionTarget('what is 128 / 4?')).toBeNull();
    expect(chatActionTarget('open calculator and click 9')).toBe('windows');
  });

  it('routes persistent tasks and reminders to Chat', () => {
    expect(chatActionTarget('Remind me to call Raj at 6 PM')).toBeNull();
    expect(chatActionTarget('What are my pending tasks?')).toBeNull();
    expect(chatActionTarget('Mark call Raj done')).toBeNull();
    const plan = planChatTask('Remind me to pay electricity bill tomorrow 9 AM', {
      actionMode: 'auto',
      autoSwitch: true,
      deepResearch: false,
      models: MODELS,
      currentModel: 'qwen3.5:4b',
    });
    expect(plan.targetAgent).toBe('chat');
    expect(plan.action).toBeNull();
    expect(plan.application).toBe('Tasks & Reminders');
  });

  it('routes installed desktop app goals like open ChatGPT to Windows Operator without taskbar hints', () => {
    expect(chatActionTarget('open ChatGPT')).toBe('windows');
    expect(chatActionTarget('open ChatGPT and write a 2 line poem')).toBe('windows');
    expect(chatActionTarget('open Obsidian')).toBe('windows');
    expect(chatActionTarget('open chatgpt.com in browser')).toBe('browser');

    const plan = planChatTask('open ChatGPT', {
      actionMode: 'auto',
      autoSwitch: true,
      deepResearch: false,
      models: MODELS,
      currentModel: 'hermes3:8b',
    });
    expect(plan.targetAgent).toBe('windows');
    expect(plan.action).toBe('windows');
    expect(plan.application).toBe('ChatGPT');
  });
});
