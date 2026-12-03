// SPDX-License-Identifier: GPL-2.0-only
/*
 * Clean 6.12.119 C reconstruction of ColorOS 17 Oplus HANS bridge (oplus_hans.ko)
 * Wire ABI verified against v7.10 /vendor/etc/hans/oplus_hans.ko & /system_ext/bin/hans.
 * Compiled with -mgeneral-regs-only (zero unprotected NEON/FP instructions).
 */

#include <linux/cred.h>
#include <linux/freezer.h>
#include <linux/cgroup.h>
#include <linux/hashtable.h>
#include <linux/ip.h>
#include <linux/ipv6.h>
#include <linux/jiffies.h>
#include <linux/kernel.h>
#include <linux/ktime.h>
#include <linux/list.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/netfilter.h>
#include <linux/netfilter_ipv4.h>
#include <linux/netfilter_ipv6.h>
#include <linux/pid.h>
#include <linux/rbtree.h>
#include <linux/rcupdate.h>
#include <linux/rtnetlink.h>
#include <linux/sched.h>
#include <linux/sched/signal.h>
#include <linux/skbuff.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/string.h>
#include <linux/tcp.h>
#include <linux/uaccess.h>
#include <net/genetlink.h>
#include <net/ipv6.h>
#include <net/net_namespace.h>
#include <net/sock.h>
#include <trace/hooks/binder.h>
#include <trace/hooks/signal.h>
#include <uapi/linux/android/binder.h>
#include "binder_internal.h"

/* Message types matching system_ext/bin/hans */
enum hans_msg_type {
	HANS_MSG_ASYNC_BINDER		= 0,
	HANS_MSG_SYNC_BINDER		= 1,
	HANS_MSG_FROZEN_TRANS		= 2,
	HANS_MSG_SIGNAL			= 3,
	HANS_MSG_PKG			= 4,
	HANS_MSG_FROZEN_TRANS_ALL	= 7,
	HANS_MSG_LOOP_BACK		= 8,
	HANS_MSG_MAX			= 9,
};

enum hans_pkg_cmd {
	HANS_PKG_ADD_UID		= 0,
	HANS_PKG_ADD_PUID		= 1,
	HANS_PKG_DEL_UID_OR_ALL		= 2,
	HANS_PKG_CMD_MAX		= 3,
};

#define HANS_GENL_FAMILY_NAME		"oplus_hans"
#define HANS_GENL_VERSION		1
#define HANS_GENL_CMD			1
#define HANS_GENL_ATTR			1
#define HANS_KERN_PORT_MAGIC		0x15356
#define HANS_RPC_NAME_LEN		140
#define HANS_LOOP_BACK_PORT		(-8000)

/* Exact 176-byte (0xb0) wire layout verified against v7.10 oplus_hans.ko */
struct hans_message {
	s32 type;			/* +0x00 */
	s32 port;			/* +0x04 */
	s32 caller_uid;			/* +0x08 */
	s32 caller_pid;			/* +0x0c */
	s32 target_pid;			/* +0x10 */
	s32 target_uid;			/* +0x14 (also uid for PKG/FROZEN_TRANS) */
	s32 pkg_cmd;			/* +0x18 */
	s32 code;			/* +0x1c (also code / signal / flags) */
	char rpc_name[HANS_RPC_NAME_LEN]; /* +0x20 */
	s32 opt;			/* +0xac (persistent / frozen_check_type) */
};
static_assert(sizeof(struct hans_message) == 176);

struct hans_uid_node {
	u32 uid;
	struct hlist_node node;
};

struct hans_puid_node {
	u32 uid;
	unsigned long jiffies;
	struct hlist_node node;
};

/* Keep local/exported names clear for ABI readability */
static s32 hans_deamon_port = -1;
static DEFINE_RATELIMIT_STATE(hans_log_rs, HZ, 1);

static DEFINE_SPINLOCK(map_lock);
#define HANS_UID_BITS	6
#define HANS_PUID_BITS	5
static DEFINE_HASHTABLE(uid_map, HANS_UID_BITS);
static DEFINE_HASHTABLE(p_uid_map, HANS_PUID_BITS);

static struct hlist_head *binder_procs;
static struct mutex *binder_procs_lock;

/* Local subset mirroring drivers/android/binder_internal.h only if needed via opaque access?
 * Wait: include drivers/android/binder_internal.h at compile time via -Idrivers/android in Kbuild
 * so zero hardcoded offsets exist! */
static struct genl_family hans_genl_family;

static inline bool hans_task_frozen_or_freezing(struct task_struct *p)
{
	if (!p)
		return false;
	return (READ_ONCE(p->__state) & TASK_FROZEN) ||
	       cgroup_task_frozen(p) || freezing(p);
}

static inline uid_t hans_task_uid(struct task_struct *p)
{
	uid_t uid;

	rcu_read_lock();
	uid = from_kuid(&init_user_ns, task_uid(p));
	rcu_read_unlock();
	return uid;
}

static size_t hans_strcpy(char *dst, const char *src, size_t size)
{
	return strscpy(dst, src, size);
}

static int hans_report(enum hans_msg_type type, s32 caller_pid, s32 caller_uid,
		       s32 target_pid, s32 target_uid, const char *name, s32 code)
{
	struct sk_buff *skb;
	struct nlmsghdr *nlh;
	struct hans_message msg;
	void *hdr;
	s32 port = READ_ONCE(hans_deamon_port);

	if (port == -1) {
		pr_err("%s: hans_deamon_port invalid!\n", __func__);
		return -1;
	}
	if ((u32)type >= HANS_MSG_MAX) {
		pr_err("%s: type = %d invalid!\n", __func__, type);
		return -1;
	}

	skb = nlmsg_new(NLMSG_DEFAULT_SIZE, GFP_ATOMIC);
	if (!skb) {
		pr_err("oplus_hans: new genlmsg alloc failed\n");
		return -1;
	}

	hdr = genlmsg_put(skb, port, 0, &hans_genl_family, 0, HANS_GENL_CMD);
	if (!hdr) {
		pr_err("%s: genl_msg_prepare_usr_msg failed!\n", __func__);
		nlmsg_free(skb);
		return -1;
	}

	memset(&msg, 0, sizeof(msg));
	msg.type = type;
	msg.port = HANS_KERN_PORT_MAGIC;
	msg.caller_uid = caller_uid;
	msg.caller_pid = caller_pid;
	msg.target_pid = target_pid;
	msg.target_uid = target_uid;
	msg.pkg_cmd = -1;
	msg.code = code;
	if (name)
		hans_strcpy(msg.rpc_name, name, sizeof(msg.rpc_name));

	if (nla_put(skb, HANS_GENL_ATTR, sizeof(msg), &msg)) {
		pr_err("%s: genl_msg_mk_usr_msg failed!\n", __func__);
		nlmsg_free(skb);
		return -1;
	}

	nlh = (struct nlmsghdr *)skb->data;
	nlh->nlmsg_len = skb->len;

	if (genlmsg_unicast(&init_net, skb, port) < 0) {
		pr_err("%s: genlmsg_unicast failed!\n", __func__);
		return -1;
	}

	return 0;
}

static void hans_kern_support_cgrpv2(void)
{
	hans_report(HANS_MSG_PKG, -1, -1, -1, -1, "PKG", -99);
	pr_err("%s: hans support cgroupv2\n", __func__);
}

static int hans_find_remove_monitored_uid_hash(u32 uid)
{
	struct hans_uid_node *entry;
	struct hlist_node *tmp;
	unsigned long flags;

	spin_lock_irqsave(&map_lock, flags);
	hash_for_each_possible_safe(uid_map, entry, tmp, node, uid) {
		if (entry->uid == uid) {
			hash_del(&entry->node);
			kfree(entry);
			spin_unlock_irqrestore(&map_lock, flags);
			pr_warn("hans uid %d found and removed from uid_map\n", uid);
			return 1;
		}
	}
	spin_unlock_irqrestore(&map_lock, flags);
	return 0;
}

static void hans_save_persistent_uid_info_hash(u32 uid, struct sk_buff *skb)
{
	struct hans_puid_node *entry;
	unsigned long flags;
	const struct iphdr *iph;
	const struct ipv6hdr *ip6h;
	__be16 tot_len;

	if (!skb || !skb_network_header_was_set(skb) || !skb_transport_header_was_set(skb))
		return;

	iph = ip_hdr(skb);
	if (!iph)
		return;

	if (iph->version == 4) {
		if (iph->protocol != IPPROTO_TCP)
			return;
		tot_len = ntohs(iph->tot_len);
		if ((u32)(iph->ihl * 4 + tcp_hdrlen(skb)) >= tot_len)
			return;
	} else if (iph->version == 6) {
		ip6h = ipv6_hdr(skb);
		if (!ip6h || ip6h->nexthdr != IPPROTO_TCP)
			return;
		if (tcp_hdrlen(skb) >= ntohs(ip6h->payload_len))
			return;
	} else {
		return;
	}

	spin_lock_irqsave(&map_lock, flags);
	hash_for_each_possible(p_uid_map, entry, node, uid) {
		if (entry->uid == uid) {
			entry->jiffies = jiffies;
			break;
		}
	}
	spin_unlock_irqrestore(&map_lock, flags);
}

static unsigned int hans_nf_ipv4v6_in(void *priv, struct sk_buff *skb,
				      const struct nf_hook_state *state)
{
	const struct iphdr *iph;
	struct sock *sk;
	kuid_t kuid;
	u32 uid;
	int proto, thoff = 0;
	u16 frag_off = 0;

	if (!skb || !state || !skb->len) {
		pr_err("%s, buffer empty\n", __func__);
		return NF_ACCEPT;
	}
	if (state->hook != NF_INET_LOCAL_IN || !state->in)
		return NF_ACCEPT;

	iph = ip_hdr(skb);
	if (!iph)
		return NF_ACCEPT;

	if (iph->version == 6) {
		proto = ipv6_find_hdr(skb, &thoff, -1, &frag_off, NULL);
		if (proto != IPPROTO_TCP)
			return NF_ACCEPT;
	} else if (iph->version == 4) {
		if (iph->protocol != IPPROTO_TCP)
			return NF_ACCEPT;
	} else {
		return NF_ACCEPT;
	}

	sk = skb_to_full_sk(skb);
	if (!sk || !sk_fullsock(sk))
		return NF_ACCEPT;

	/*
	 * Read sk_uid locklessly on verified full sockets only: never call
	 * sock_i_uid() in NET_RX softirq (TIME_WAIT inet_timewait_sock lacks
	 * sk_callback_lock and would permanently deadlock queued_read_lock).
	 */
	kuid = READ_ONCE(sk->sk_uid);
	uid = from_kuid(&init_user_ns, kuid);
	if (uid < 10000)
		return NF_ACCEPT;

	hans_save_persistent_uid_info_hash(uid, skb);
	if (hans_find_remove_monitored_uid_hash(uid)) {
		if (hans_report(HANS_MSG_PKG, -1, -1, -1, uid, "PKG", -1))
			pr_err("%s: hans_report PKG failed!, uid = %d\n", __func__, uid);
	}

	return NF_ACCEPT;
}

static struct nf_hook_ops hans_nf_ops[] = {
	{
		.hook		= hans_nf_ipv4v6_in,
		.pf		= NFPROTO_IPV4,
		.hooknum	= NF_INET_LOCAL_IN,
		.priority	= 226,
	},
	{
		.hook		= hans_nf_ipv4v6_in,
		.pf		= NFPROTO_IPV6,
		.hooknum	= NF_INET_LOCAL_IN,
		.priority	= 226,
	},
};

static int hans_netfilter_init(void)
{
	struct net *net, *last = NULL;
	int err = 0;

	rtnl_lock();
	for_each_net(net) {
		err = nf_register_net_hooks(net, hans_nf_ops, ARRAY_SIZE(hans_nf_ops));
		if (err) {
			pr_err("%s: register netfilter hooks failed!\n", __func__);
			last = net;
			break;
		}
	}
	if (err) {
		for_each_net(net) {
			if (net == last)
				break;
			nf_unregister_net_hooks(net, hans_nf_ops, ARRAY_SIZE(hans_nf_ops));
		}
		rtnl_unlock();
		return -1;
	}
	rtnl_unlock();
	return 0;
}

static void hans_netfilter_deinit(void)
{
	struct net *net;

	rtnl_lock();
	for_each_net(net)
		nf_unregister_net_hooks(net, hans_nf_ops, ARRAY_SIZE(hans_nf_ops));
	rtnl_unlock();
}

static void hans_network_cmd_parse(u32 uid, s32 persistent, u32 cmd)
{
	struct hans_uid_node *u_entry, *u_tmp;
	struct hans_puid_node *p_entry, *p_tmp;
	struct hlist_node *tmp;
	unsigned long flags;
	int bkt;

	if (cmd >= HANS_PKG_CMD_MAX) {
		pr_err("%s: pkg_cmd type invalid %d\n", __func__, cmd);
		return;
	}

	if (cmd == 2) {
		/* Delete all UID/PUID entries when uid == (u32)-1? No: match cmd == 2 flush-all in hans */
		spin_lock_irqsave(&map_lock, flags);
		hash_for_each_safe(uid_map, bkt, tmp, u_entry, node) {
			hash_del(&u_entry->node);
			kfree(u_entry);
		}
		hash_for_each_safe(p_uid_map, bkt, tmp, p_entry, node) {
			hash_del(&p_entry->node);
			kfree(p_entry);
		}
		spin_unlock_irqrestore(&map_lock, flags);
		return;
	}

	if (cmd == 1) {
		hans_find_remove_monitored_uid_hash(uid);
		return;
	}

	/* cmd == 0: add uid (or remove persistent if persistent == 2, add puid if persistent == 1) */
	spin_lock_irqsave(&map_lock, flags);
	if (persistent == 2) {
		hash_for_each_possible_safe(p_uid_map, p_entry, tmp, node, uid) {
			if (p_entry->uid == uid) {
				hash_del(&p_entry->node);
				kfree(p_entry);
				spin_unlock_irqrestore(&map_lock, flags);
				pr_warn("hans uid %d removed from p_uid_map\n", uid);
				return;
			}
		}
		spin_unlock_irqrestore(&map_lock, flags);
		pr_warn("hans uid %d to remove not found in p_uid_map\n", uid);
		return;
	}

	if (persistent == 1) {
		hash_for_each_possible(p_uid_map, p_entry, node, uid) {
			if (p_entry->uid == uid) {
				spin_unlock_irqrestore(&map_lock, flags);
				pr_warn("hans uid %d is already in p_uid_map\n", uid);
				return;
			}
		}
		p_tmp = kmalloc(sizeof(*p_tmp), GFP_ATOMIC);
		if (!p_tmp) {
			spin_unlock_irqrestore(&map_lock, flags);
			pr_warn("hans uid %d not added to p_uid_map due to no memory\n", uid);
			return;
		}
		p_tmp->uid = uid;
		p_tmp->jiffies = 0;
		hash_add(p_uid_map, &p_tmp->node, uid);
		spin_unlock_irqrestore(&map_lock, flags);
		pr_warn("hans uid %d added to p_uid_map\n", uid);
		return;
	}

	/* Also check if p_uid_map received packet within last 1s (< HZ) */
	hash_for_each_possible(p_uid_map, p_entry, node, uid) {
		if (p_entry->uid == uid && time_before(jiffies, p_entry->jiffies + HZ)) {
			unsigned long last_j = p_entry->jiffies;
			spin_unlock_irqrestore(&map_lock, flags);
			pr_warn("hans uid=%d, jiffies=%lu, less than 1 second after receiving last packet\n",
				uid, last_j);
			if (hans_report(HANS_MSG_PKG, -1, uid, -1, uid, "PKG", -1))
				pr_err("%s: hans_report PKG failed!, uid = %d\n", __func__, uid);
			return;
		}
	}

	hash_for_each_possible(uid_map, u_entry, node, uid) {
		if (u_entry->uid == uid) {
			spin_unlock_irqrestore(&map_lock, flags);
			return;
		}
	}

	u_tmp = kmalloc(sizeof(*u_tmp), GFP_ATOMIC);
	if (!u_tmp) {
		spin_unlock_irqrestore(&map_lock, flags);
		pr_warn("hans uid %d not added to uid_map due to no memory\n", uid);
		return;
	}
	u_tmp->uid = uid;
	hash_add(uid_map, &u_tmp->node, uid);
	spin_unlock_irqrestore(&map_lock, flags);
	pr_warn("hans uid %d added to uid_map\n", uid);
}

static void binder_preset_handler(void *data, struct hlist_head *hhead,
				  struct mutex *lock, struct binder_proc *proc)
{
	if (!binder_procs)
		binder_procs = hhead;
	if (!binder_procs_lock)
		binder_procs_lock = lock;
}

static void binder_trans_handler(void *data, struct binder_proc *target_proc,
				 struct binder_proc *proc,
				 struct binder_thread *thread,
				 struct binder_transaction_data *tr)
{
	char buf_data[HANS_RPC_NAME_LEN];
	char name_buf[HANS_RPC_NAME_LEN];
	size_t max_size, i, j = 0;
	u16 *utf16;
	uid_t target_uid;

	if (!tr || !target_proc || !proc || !target_proc->tsk || !proc->tsk)
		return;

	target_uid = hans_task_uid(target_proc->tsk);
	if (target_uid < 10001)
		return;
	if (target_proc->pid == proc->pid)
		return;
	if (!hans_task_frozen_or_freezing(target_proc->tsk))
		return;

	if (!(tr->flags & TF_ONE_WAY)) {
		hans_report(HANS_MSG_SYNC_BINDER,
			    proc->pid, hans_task_uid(proc->tsk),
			    target_proc->pid, target_uid,
			    "SYNC_BINDER", -1);
		return;
	}

	memset(buf_data, 0, sizeof(buf_data));
	memset(name_buf, 0, sizeof(name_buf));
	max_size = tr->data_size > sizeof(buf_data) ? sizeof(buf_data) : tr->data_size;
	if (max_size > 16) {
		if (copy_from_user(buf_data, (const void __user *)(uintptr_t)tr->data.ptr.buffer, max_size) == 0) {
			utf16 = (u16 *)(buf_data + 16);
			for (i = 0; i < (max_size - 16) / 2 && j < sizeof(name_buf) - 1; i++) {
				if (utf16[i] == 0)
					break;
				name_buf[j++] = (char)(utf16[i] & 0xff);
			}
		}
	}

	hans_report(HANS_MSG_ASYNC_BINDER,
		    proc->pid, hans_task_uid(proc->tsk),
		    target_proc->pid, target_uid,
		    name_buf, (s32)tr->code);
}

static void binder_reply_handler(void *data, struct binder_proc *target_proc,
				 struct binder_proc *proc,
				 struct binder_thread *thread,
				 struct binder_transaction_data *tr)
{
	uid_t target_uid;

	if (!target_proc || !proc || !target_proc->tsk || !proc->tsk)
		return;

	target_uid = hans_task_uid(target_proc->tsk);
	if (target_uid > 2000)
		return;
	if (target_proc->pid == proc->pid)
		return;
	if (!hans_task_frozen_or_freezing(target_proc->tsk))
		return;

	hans_report(HANS_MSG_SYNC_BINDER,
		    proc->pid, hans_task_uid(proc->tsk),
		    target_proc->pid, target_uid,
		    "SYNC_BINDER_REPLY", -1);
}

static void binder_alloc_handler(void *data, size_t size, size_t *free_async_space,
				 int is_async, bool *should_fail)
{
	struct binder_alloc *alloc;
	struct binder_proc *target_proc;
	struct task_struct *self = current;
	uid_t target_uid;

	if (!is_async || !free_async_space)
		return;
	if (*free_async_space >= size * 3 + 0x138 && (*free_async_space >> 12) <= 24)
		return;

	alloc = container_of(free_async_space, struct binder_alloc, free_async_space);
	target_proc = container_of(alloc, struct binder_proc, alloc);
	if (!target_proc || !target_proc->tsk)
		return;
	if (!hans_task_frozen_or_freezing(target_proc->tsk))
		return;

	target_uid = hans_task_uid(target_proc->tsk);
	hans_report(HANS_MSG_ASYNC_BINDER,
		    self->tgid, hans_task_uid(self),
		    target_proc->pid, target_uid,
		    "free_buffer_full", -1);
}

static void send_signal_handler(void *data, int sig, struct task_struct *killer,
				struct task_struct *dst)
{
	const unsigned int watched_sigs = (1U << 3) | (1U << 6) | (1U << 9) | (1U << 15);
	uid_t k_uid, d_uid;

	if (!killer || !dst)
		return;
	if (!hans_task_frozen_or_freezing(dst))
		return;
	if ((u32)sig > 15 || !(watched_sigs & (1U << sig)))
		return;

	k_uid = hans_task_uid(killer);
	d_uid = hans_task_uid(dst);
	if (hans_report(HANS_MSG_SIGNAL, killer->tgid, k_uid, dst->tgid, d_uid, "signal", sig) == -1)
		pr_err("HANS: report signal-freeze failed, sig = %d, caller = %d, target_uid = %d\n",
		       sig, killer->tgid, d_uid);
}

static int register_hans_vendor_hooks(void)
{
	int rc;

	rc = register_trace_android_vh_binder_preset(binder_preset_handler, NULL);
	if (rc) {
		pr_err("register_trace_android_vh_binder_preset failed, rc=%d\n", rc);
		return rc;
	}
	rc = register_trace_android_vh_binder_trans(binder_trans_handler, NULL);
	if (rc) {
		pr_err("register_trace_android_vh_binder_trans failed,  rc=%d\n", rc);
		return rc;
	}
	rc = register_trace_android_vh_binder_reply(binder_reply_handler, NULL);
	if (rc) {
		pr_err("register_trace_android_vh_binder_reply failed, rc=%d\n", rc);
		return rc;
	}
	rc = register_trace_android_vh_binder_alloc_new_buf_locked(binder_alloc_handler, NULL);
	if (rc) {
		pr_err("register_trace_android_vh_binder_alloc_new_buf_locked failed, rc=%d\n", rc);
		return rc;
	}
	rc = register_trace_android_vh_do_send_sig_info(send_signal_handler, NULL);
	if (rc) {
		pr_err("register_trace_android_vh_do_send_sig_info failed, rc=%d\n", rc);
		return rc;
	}
	return 0;
}

static void unregister_hans_vendor_hooks(void)
{
	unregister_trace_android_vh_binder_preset(binder_preset_handler, NULL);
	unregister_trace_android_vh_binder_trans(binder_trans_handler, NULL);
	unregister_trace_android_vh_binder_reply(binder_reply_handler, NULL);
	unregister_trace_android_vh_binder_alloc_new_buf_locked(binder_alloc_handler, NULL);
	unregister_trace_android_vh_do_send_sig_info(send_signal_handler, NULL);
}

static int hans_check_binder_work_type(struct list_head *list, const char *label,
				       s32 uid, int msg_type, bool *found_out)
{
	struct binder_work *w;

	list_for_each_entry(w, list, entry) {
		if (!w)
			continue;
		if (w->type == BINDER_WORK_TRANSACTION) {
			/* Any pending transaction targets this frozen proc */
			*found_out = true;
			return 1;
		}
		if (w->type != BINDER_WORK_RETURN_ERROR &&
		    w->type != BINDER_WORK_TRANSACTION_COMPLETE &&
		    w->type != BINDER_WORK_DEAD_BINDER) {
			*found_out = true;
			return 1;
		}
	}
	(void)label;
	(void)uid;
	(void)msg_type;
	return 0;
}

static void hans_check_uid_proc_status_detail(struct binder_proc *proc, s32 msg_type, u32 uid)
{
	ktime_t now = ktime_get();
	struct rb_node *n;
	bool found = false;

	spin_lock(&proc->inner_lock);
	for (n = rb_first(&proc->threads); n; n = rb_next(n)) {
		struct binder_thread *thread = rb_entry(n, struct binder_thread, rb_node);
		struct binder_transaction *t = thread->transaction_stack;

		if (t && t->to_thread == thread && t->start_time) {
			s64 delta_ms = ktime_to_ms(ktime_sub(now, t->start_time));
			if (delta_ms >= 30000)
				pr_err("HANS binder: incoming transaction delta time %lldms\n", delta_ms);
		}
		if (hans_check_binder_work_type(&thread->todo, "FROZEN_TRANS_THREAD", uid, msg_type, &found)) {
			spin_unlock(&proc->inner_lock);
			hans_report(msg_type, -1, -1, -1, uid, "FROZEN_TRANS_THREAD", 1);
			return;
		}
	}
	if (hans_check_binder_work_type(&proc->todo, "FROZEN_TRANS_PROC", uid, msg_type, &found)) {
		spin_unlock(&proc->inner_lock);
		hans_report(msg_type, -1, -1, -1, uid, "FROZEN_TRANS_PROC", 1);
		return;
	}
	spin_unlock(&proc->inner_lock);
}

static void hans_check_frozen_transcation(u32 uid, s32 msg_type, s32 frozen_check_type)
{
	struct binder_proc *proc;
	bool pending;

	if (!binder_procs || !binder_procs_lock)
		return;

	mutex_lock(binder_procs_lock);
	hlist_for_each_entry(proc, binder_procs, proc_node) {
		uid_t puid;

		if (!proc->tsk)
			continue;
		puid = hans_task_uid(proc->tsk);
		if (puid != uid)
			continue;

		if (frozen_check_type == 2) {
			hans_check_uid_proc_status_detail(proc, msg_type, uid);
			continue;
		}

		pending = false;
		spin_lock(&proc->inner_lock);
		hans_check_binder_work_type(&proc->todo, "FROZEN_TRANS_PROC", uid, msg_type, &pending);
		if (!pending) {
			struct rb_node *n;
			for (n = rb_first(&proc->threads); n; n = rb_next(n)) {
				struct binder_thread *th = rb_entry(n, struct binder_thread, rb_node);
				if (hans_check_binder_work_type(&th->todo, "FROZEN_TRANS_THREAD", uid, msg_type, &pending))
					break;
			}
		}
		spin_unlock(&proc->inner_lock);

		if (pending)
			hans_report(msg_type, -1, -1, -1, uid, "FROZEN_TRANS_PROC", 1);
	}
	mutex_unlock(binder_procs_lock);
}

static int hans_handler(struct sk_buff *skb, struct genl_info *info)
{
	const struct hans_message *msg;
	struct nlmsghdr *nlh;
	struct nlattr *na;

	if (!skb) {
		pr_err("%s: recv skb NULL!\n", __func__);
		return -1;
	}

	if (info && info->attrs && info->attrs[HANS_GENL_ATTR]) {
		na = info->attrs[HANS_GENL_ATTR];
		if (nla_len(na) < sizeof(*msg) - sizeof(msg->opt)) {
			pr_err("%s: hans_message len check faied! len = %d\tmin_expected_len = %lu!\n",
			       __func__, nla_len(na), (unsigned long)sizeof(*msg));
			return -1;
		}
		msg = nla_data(na);
	} else {
		if (skb->len < NLMSG_HDRLEN)
			return 0;
		nlh = (struct nlmsghdr *)skb->data;
		na = (struct nlattr *)((u8 *)nlh + NLMSG_HDRLEN + GENL_HDRLEN);
		if (na->nla_type != HANS_GENL_ATTR)
			return 0;
		if (nla_len(na) < sizeof(*msg) - sizeof(msg->opt)) {
			pr_err("%s: hans_message len check faied! len = %d\tmin_expected_len = %lu!\n",
			       __func__, nla_len(na), (unsigned long)sizeof(*msg));
			return -1;
		}
		msg = nla_data(na);
	}

	if (msg->port < 0) {
		pr_err("%s: portid = %d invalid!\n", __func__, msg->port);
		return -1;
	}
	if ((u32)msg->type >= HANS_MSG_MAX) {
		pr_err("%s: type = %d invalid!\n", __func__, msg->type);
		return -1;
	}

	if (READ_ONCE(hans_deamon_port) == -1 && msg->type != HANS_MSG_LOOP_BACK) {
		pr_err("%s: handshake not setup, type = %d!\n", __func__, msg->type);
		return -1;
	}

	switch (msg->type) {
	case HANS_MSG_LOOP_BACK:
		WRITE_ONCE(hans_deamon_port, msg->port);
		hans_report(HANS_MSG_LOOP_BACK, -1, -1, -1, -1, "loop back", 2);
		pr_err("%s: --> LOOP_BACK, port = %d\n", __func__, msg->port);
		hans_kern_support_cgrpv2();
		break;
	case HANS_MSG_FROZEN_TRANS:
	case HANS_MSG_FROZEN_TRANS_ALL:
		if (msg->target_uid == HANS_LOOP_BACK_PORT) {
			hans_report(HANS_MSG_PKG, -1, -1, -1, -1, "PKG", -99);
			pr_err("%s: hans support cgroupv2\n", __func__);
		} else {
			s32 check_type = na->nla_len >= NLA_HDRLEN + sizeof(*msg) ? msg->opt : 0;
			if (__ratelimit(&hans_log_rs))
				pr_err("%s: --> FROZEN_TRANS, uid = %d, frozen_check_type = %d\n",
				       __func__, msg->target_uid, check_type);
			hans_check_frozen_transcation((u32)msg->target_uid, msg->type, check_type);
		}
		break;
	case HANS_MSG_PKG: {
		s32 persistent = na->nla_len >= NLA_HDRLEN + sizeof(*msg) ? msg->opt : 0;
		if (__ratelimit(&hans_log_rs))
			pr_err("%s: --> PKG, uid = %d, persistent = %d, pkg_cmd = %d\n",
			       __func__, msg->target_uid, persistent, msg->pkg_cmd);
		hans_network_cmd_parse((u32)msg->target_uid, persistent, (u32)msg->pkg_cmd);
		break;
	}
	default:
		pr_err("%s: hans_messag type invalid %d\n", __func__, msg->type);
		break;
	}

	return 0;
}

static const struct genl_ops hans_genl_ops[] = {
	{
		.cmd	= HANS_GENL_CMD,
		.doit	= hans_handler,
	},
};

static struct genl_family hans_genl_family = {
	.hdrsize	= 0,
	.name		= HANS_GENL_FAMILY_NAME,
	.version	= HANS_GENL_VERSION,
	.maxattr	= HANS_GENL_ATTR,
	.resv_start_op	= 2,
	.ops		= hans_genl_ops,
	.n_ops		= ARRAY_SIZE(hans_genl_ops),
	.module		= THIS_MODULE,
};

static int __init hans_core_init(void)
{
	int rc;

	rc = genl_register_family(&hans_genl_family);
	if (rc) {
		pr_err("%s: genl_register_family error!\n", __func__);
		return -1;
	}

	rc = register_hans_vendor_hooks();
	if (rc) {
		pr_err("%s: hans vendor hook register failed!\n", __func__);
		goto err_hooks;
	}

	WRITE_ONCE(hans_deamon_port, -1);
	if (hans_netfilter_init()) {
		pr_err("%s: netfilter init failed!\n", __func__);
		goto err_nf;
	}

	pr_info("%s: -\n", __func__);
	return 0;

err_nf:
err_hooks:
	unregister_hans_vendor_hooks();
	genl_unregister_family(&hans_genl_family);
	return -1;
}

static void __exit hans_core_exit(void)
{
	genl_unregister_family(&hans_genl_family);
	unregister_hans_vendor_hooks();
	hans_netfilter_deinit();
	pr_info("%s: -\n", __func__);
}

module_init(hans_core_init);
module_exit(hans_core_exit);
MODULE_LICENSE("GPL v2");
MODULE_AUTHOR("Oplus (6.12 clean bridge)");
MODULE_DESCRIPTION("Oplus HANS ColorOS 17 freezer bridge for Linux 6.12");
