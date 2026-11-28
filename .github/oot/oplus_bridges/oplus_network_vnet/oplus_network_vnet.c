// SPDX-License-Identifier: GPL-2.0-only
/*
 * Clean 6.12.119 C reconstruction of ColorOS 17 Oplus Virtual Net (oplus_network_vnet.ko)
 * Wire ABI verified against v7.10 /odm/lib/modules/oplus_network_vnet.ko & oplus_vnet.rc.
 * Compiled with -mgeneral-regs-only (zero unprotected NEON/FP instructions).
 */

#include <linux/etherdevice.h>
#include <linux/if_arp.h>
#include <linux/if_ether.h>
#include <linux/in.h>
#include <linux/init.h>
#include <linux/ip.h>
#include <linux/kernel.h>
#include <linux/module.h>
#include <linux/netdevice.h>
#include <linux/netfilter.h>
#include <linux/netfilter_netdev.h>
#include <linux/random.h>
#include <linux/rcupdate.h>
#include <linux/rtnetlink.h>
#include <linux/skbuff.h>
#include <linux/spinlock.h>
#include <linux/sysctl.h>
#include <net/arp.h>
#include <net/neighbour.h>
#include <net/net_namespace.h>
#include <net/rtnetlink.h>

enum {
	IFLA_OVNET_UNSPEC,
	IFLA_OVNET_BIND_IF,
	IFLA_OVNET_PEER_ADDR,
	__IFLA_OVNET_MAX,
};
#define IFLA_OVNET_MAX (__IFLA_OVNET_MAX - 1)

struct ovnet_priv {
	u32 bind_if;
	u32 peer_addr;
	struct net_device *bind_dev;
	struct nf_hook_ops nf_ops;
};

#define OVNET_MAX_IF_MAP	16

struct ovnet_if_map {
	u32 ovnet_if;
	u32 org_if;
};

static int numvnets = 3;
module_param(numvnets, int, 0444);
MODULE_PARM_DESC(numvnets, "Number of ovnet devices");

static int s_debug;
static int s_enable = 1;
static struct ctl_table_header *s_ovnet_table_header;

static DEFINE_SPINLOCK(s_if_lock);
static struct ovnet_if_map s_if_map[OVNET_MAX_IF_MAP];
static int s_map_cnt;

static void update_ovnet_org_if(u32 org_if, u32 ovnet_if)
{
	int free_idx = -1;
	int i;

	spin_lock(&s_if_lock);
	for (i = 0; i < OVNET_MAX_IF_MAP; i++) {
		if (!s_if_map[i].ovnet_if) {
			if (free_idx == -1)
				free_idx = i;
			continue;
		}
		if (s_if_map[i].ovnet_if == ovnet_if) {
			if (s_if_map[i].org_if == org_if) {
				pr_info("OVNET:ifmap not update!!! \n");
			} else {
				pr_info("OVNET:ifmap update!!! \n");
				s_if_map[i].org_if = org_if;
			}
			spin_unlock(&s_if_lock);
			return;
		}
		if (s_if_map[i].org_if == org_if) {
			pr_info("OVNET:ifmap 2 update!!! \n");
			s_if_map[i].ovnet_if = ovnet_if;
			spin_unlock(&s_if_lock);
			return;
		}
	}

	if (free_idx == -1) {
		pr_info("OVNET:unavailable position for new key-value\n");
	} else {
		s_if_map[free_idx].ovnet_if = ovnet_if;
		s_if_map[free_idx].org_if = org_if;
		s_map_cnt++;
	}
	spin_unlock(&s_if_lock);
}

static void del_if_map_by_ovnet(u32 ovnet_if)
{
	int i;

	spin_lock(&s_if_lock);
	for (i = 0; i < OVNET_MAX_IF_MAP; i++) {
		if (s_if_map[i].ovnet_if == ovnet_if) {
			s_if_map[i].ovnet_if = 0;
			s_if_map[i].org_if = 0;
			s_map_cnt--;
			break;
		}
	}
	spin_unlock(&s_if_lock);
}

static unsigned int ovnet_dev_ingress_hook(void *priv, struct sk_buff *skb,
					   const struct nf_hook_state *state)
{
	struct net_device *ovnet_dev = NULL;
	struct ovnet_priv *op;
	const struct iphdr *iph;
	u32 ovnet_ifindex = 0;
	u32 org_ifindex;
	int i;

	if (s_debug)
		pr_info("OVNET:cell_dev_ingress_hook enter!\n");

	if (!s_enable)
		return NF_ACCEPT;

	org_ifindex = skb->skb_iif;
	if (!org_ifindex)
		return NF_ACCEPT;

	spin_lock(&s_if_lock);
	for (i = 0; i < OVNET_MAX_IF_MAP; i++) {
		if (s_if_map[i].org_if == org_ifindex) {
			ovnet_ifindex = s_if_map[i].ovnet_if;
			break;
		}
	}
	spin_unlock(&s_if_lock);

	if (!ovnet_ifindex)
		return NF_ACCEPT;

	rcu_read_lock();
	ovnet_dev = dev_get_by_index_rcu(dev_net(skb->dev), ovnet_ifindex);
	if (!ovnet_dev) {
		rcu_read_unlock();
		if (s_debug)
			pr_info("OVNET:cannot find redirect device for %u\n", ovnet_ifindex);
		return NF_ACCEPT;
	}

	if (skb->protocol != htons(ETH_P_IP) || !pskb_may_pull(skb, sizeof(*iph))) {
		if (s_debug)
			pr_info("OVNET:recv skb is local\n");
		rcu_read_unlock();
		return NF_ACCEPT;
	}

	iph = ip_hdr(skb);
	op = netdev_priv(ovnet_dev);
	if (!iph->saddr ||
	    (((iph->saddr ^ op->peer_addr) & 0x00ffffffU) == 0) ||
	    iph->daddr == htonl(INADDR_BROADCAST)) {
		if (s_debug)
			pr_info("OVNET:recv skb is local\n");
		rcu_read_unlock();
		return NF_ACCEPT;
	}

	skb->dev = ovnet_dev;
	skb->skb_iif = ovnet_dev->ifindex;
	ovnet_dev->stats.rx_packets++;
	ovnet_dev->stats.rx_bytes += skb->len;
	rcu_read_unlock();

	i = netif_receive_skb_core(skb);
	if (s_debug)
		pr_info("OVNET:netif_receive_skb_core return %d\n", i);
	return NF_STOLEN;
}

static int ovnet_register_dev(struct net_device *dev, u32 bind_if)
{
	struct ovnet_priv *priv = netdev_priv(dev);
	struct net_device *bind_dev;
	int err;

	pr_info("OVNET:register_dev .. %u\n", bind_if);
	if (!bind_if)
		return -1;

	rcu_read_lock();
	bind_dev = dev_get_by_index_rcu(dev_net(dev), bind_if);
	if (!bind_dev) {
		rcu_read_unlock();
		pr_info("OVNET:get dev failed!\n");
		return -1;
	}

	pr_info("OVNET:register_dev_ingress enter %s -> %s\n", dev->name, bind_dev->name);
	memset(&priv->nf_ops, 0, sizeof(priv->nf_ops));
	priv->nf_ops.hook = ovnet_dev_ingress_hook;
	priv->nf_ops.dev = bind_dev;
	priv->nf_ops.pf = NFPROTO_NETDEV;
	priv->nf_ops.hooknum = NF_NETDEV_INGRESS;
	priv->nf_ops.priority = 1;

	err = nf_register_net_hook(&init_net, &priv->nf_ops);
	if (err) {
		pr_info("OVNET:nf_register_net_hook failed! %d \n", err);
		rcu_read_unlock();
		return err;
	}

	pr_info("OVNET:nf_register_net_hook succ\n");
	dev_hold(bind_dev);
	priv->bind_dev = bind_dev;
	rcu_read_unlock();
	return 0;
}

static void ovnet_unregister_dev(struct net_device *dev)
{
	struct ovnet_priv *priv = netdev_priv(dev);

	pr_info("OVNET:ovnet_unregister_dev .... %s, bind if %u\n", dev->name, priv->bind_if);
	if (!priv->bind_dev) {
		pr_info("OVNET:bind_dev is null!\n");
		return;
	}

	pr_info("OVNET:unregister net hook! %s\n", dev->name);
	rcu_read_lock();
	nf_unregister_net_hook(&init_net, &priv->nf_ops);
	memset(&priv->nf_ops, 0, sizeof(priv->nf_ops));
	if (priv->bind_dev)
		dev_put(priv->bind_dev);
	priv->bind_dev = NULL;
	rcu_read_unlock();
}

static int ovnet_init_dev(struct net_device *dev)
{
	pr_info("OVNET:ovnet_init_dev \n");
	return 0;
}

static int ovnet_open(struct net_device *dev)
{
	pr_info("OVNET:device open...\n");
	netif_start_queue(dev);
	return 0;
}

static int ovnet_close(struct net_device *dev)
{
	pr_info("OVNET:device close...\n");
	netif_tx_stop_all_queues(dev);
	return 0;
}

static netdev_tx_t ovnet_xmit(struct sk_buff *skb, struct net_device *dev)
{
	struct ovnet_priv *priv = netdev_priv(dev);
	const struct iphdr *iph;
	int ret;

	if (s_debug)
		pr_info("OVNET:ovnet_xmit start! %d\n", dev->ifindex);

	if (skb->protocol != htons(ETH_P_IP)) {
		if (s_debug)
			pr_info("OVNET:ovnet_xmit start! protocol not support %d\n",
				ntohs(skb->protocol));
		return NETDEV_TX_OK;
	}

	if (!priv->bind_dev) {
		consume_skb(skb);
		dev->stats.tx_dropped++;
		if (s_debug)
			pr_info("OVNET:cannot find out device! %d\n", dev->ifindex);
		return NETDEV_TX_OK;
	}

	iph = ip_hdr(skb);
	if (!iph || iph->daddr == htonl(INADDR_BROADCAST) ||
	    (((iph->daddr ^ priv->peer_addr) & 0x00ffffffU) == 0)) {
		if (s_debug)
			pr_info("OVNET:warn: local packet send to this device\n");
	} else {
		dev->stats.tx_packets++;
		dev->stats.tx_bytes += skb->len;
	}

	skb->dev = priv->bind_dev;
	if (iph) {
		__be32 dst = iph->daddr;
		ret = neigh_xmit(NEIGH_ARP_TABLE, priv->bind_dev, &dst, skb);
		if (s_debug)
			pr_info("OVNET:ovnet_xmit skb %s return %d\n",
				skb->dev ? skb->dev->name : "?", ret);
	}
	return NETDEV_TX_OK;
}

static int ovnet_validate_addr(struct net_device *dev)
{
	pr_info("OVNET:ovnet_validate_addr \n");
	return 0;
}

static const struct net_device_ops ovnet_netdev_ops = {
	.ndo_init		= ovnet_init_dev,
	.ndo_open		= ovnet_open,
	.ndo_stop		= ovnet_close,
	.ndo_start_xmit		= ovnet_xmit,
	.ndo_validate_addr	= ovnet_validate_addr,
};

static void ovnet_dev_free(struct net_device *dev)
{
	pr_info("OVNET:ovnet_dev_free %s...\n", dev->name);
}

static void ovnet_setup(struct net_device *dev)
{
	u8 addr[ETH_ALEN];

	pr_info("OVNET:ovnet_setup  %s..\n", dev->name);
	dev->netdev_ops = &ovnet_netdev_ops;
	ether_setup(dev);
	dev->tx_queue_len = 500;
	dev->flags &= ~(IFF_NOARP | IFF_MULTICAST);
	dev->features |= NETIF_F_SG | NETIF_F_FRAGLIST | NETIF_F_HW_CSUM |
			 NETIF_F_GSO_SOFTWARE | NETIF_F_HIGHDMA ;
	dev->lltx = true;
	dev->hw_features |= dev->features;
	dev->vlan_features |= dev->features;
	dev->wanted_features |= dev->features;

	get_random_bytes(addr, sizeof(addr));
	addr[0] &= 0xfc;
	addr[0] |= 0x02;
	dev_addr_mod(dev, 0, addr, ETH_ALEN);

	dev->needs_free_netdev = true;
	dev->priv_destructor = ovnet_dev_free;
}

static int ovnet_validate(struct nlattr *tb[], struct nlattr *data[],
			  struct netlink_ext_ack *extack)
{
	pr_info("OVNET:cell_validate %p %p %p\n", tb, data, extack);
	return 0;
}

static int ovnet_newlink(struct net *src_net, struct net_device *dev,
			 struct nlattr *tb[], struct nlattr *data[],
			 struct netlink_ext_ack *extack)
{
	struct ovnet_priv *priv = netdev_priv(dev);
	int err;

	pr_info("OVNET:ovnet_newlink ...%s %p %p %p\n", dev->name, tb, data, extack);
	if (!data)
		return 0;

	err = register_netdevice(dev);
	if (err) {
		pr_info("OVNET:register_netdevice failed! %d\n", err);
		return err;
	}

	pr_info("OVNET:register_netdevice succ!\n");
	pr_info("OVNET:ovnet_newlink check data %d\n", dev->ifindex);

	if (data[IFLA_OVNET_BIND_IF]) {
		priv->bind_if = nla_get_u32(data[IFLA_OVNET_BIND_IF]);
		pr_info("OVNET:recv bind param %u\n", priv->bind_if);
		err = ovnet_register_dev(dev, priv->bind_if);
		if (err) {
			pr_info("OVNET:ovnet_register_dev failed! %d\n", err);
			return err;
		}
		update_ovnet_org_if(priv->bind_if, dev->ifindex);
		pr_info("OVNET:update_ovnet_org_if return ret\n");
	}
	if (data[IFLA_OVNET_PEER_ADDR]) {
		priv->peer_addr = nla_get_u32(data[IFLA_OVNET_PEER_ADDR]);
		pr_info("OVNET:recv peer addr %u\n", priv->peer_addr);
	}
	return 0;
}

static int ovnet_changelink(struct net_device *dev, struct nlattr *tb[],
			    struct nlattr *data[], struct netlink_ext_ack *extack)
{
	struct ovnet_priv *priv = netdev_priv(dev);

	pr_info("OVNET:ovnet_changelink ....%s %p %p %p\n", dev->name, tb, data, extack);
	if (!data)
		return 0;

	if (data[IFLA_OVNET_BIND_IF]) {
		u32 new_if = nla_get_u32(data[IFLA_OVNET_BIND_IF]);
		if (new_if != priv->bind_if) {
			pr_info("OVNET:change bind if %u -> %u\n", priv->bind_if, new_if);
			ovnet_unregister_dev(dev);
			priv->bind_if = new_if;
			if (new_if) {
				ovnet_register_dev(dev, new_if);
				update_ovnet_org_if(new_if, dev->ifindex);
			} else {
				del_if_map_by_ovnet(dev->ifindex);
			}
		}
	}
	if (data[IFLA_OVNET_PEER_ADDR]) {
		priv->peer_addr = nla_get_u32(data[IFLA_OVNET_PEER_ADDR]);
		pr_info("OVNET:recv peer addr %u\n", priv->peer_addr);
	}
	return 0;
}

static void ovnet_dellink(struct net_device *dev, struct list_head *head)
{
	pr_info("OVNET:ovnet_dellink ....%s\n", dev->name);
	del_if_map_by_ovnet(dev->ifindex);
	ovnet_unregister_dev(dev);
	unregister_netdevice_queue(dev, head);
}

static size_t ovnet_get_size(const struct net_device *dev)
{
	return nla_total_size(sizeof(u32)) + nla_total_size(sizeof(u32));
}

static int ovnet_fillinfo(struct sk_buff *skb, const struct net_device *dev)
{
	const struct ovnet_priv *priv = netdev_priv(dev);

	if (nla_put_u32(skb, IFLA_OVNET_BIND_IF, priv->bind_if))
		return -EMSGSIZE;
	if (nla_put_u32(skb, IFLA_OVNET_PEER_ADDR, priv->peer_addr))
		return -EMSGSIZE;
	return 0;
}

static const struct nla_policy ovnet_nl_policy[IFLA_OVNET_MAX + 1] = {
	[IFLA_OVNET_BIND_IF]	= { .type = NLA_U32 },
	[IFLA_OVNET_PEER_ADDR]	= { .type = NLA_U32 },
};

static struct rtnl_link_ops ovnet_link_ops __read_mostly = {
	.kind		= "ovnet",
	.priv_size	= sizeof(struct ovnet_priv),
	.setup		= ovnet_setup,
	.maxtype	= IFLA_OVNET_MAX,
	.policy		= ovnet_nl_policy,
	.validate	= ovnet_validate,
	.newlink	= ovnet_newlink,
	.changelink	= ovnet_changelink,
	.dellink	= ovnet_dellink,
	.get_size	= ovnet_get_size,
	.fill_info	= ovnet_fillinfo,
};

/* 6.12.119 register_net_sysctl takes ARRAY_SIZE without empty trailing {} sentinel */
static struct ctl_table s_ovnet_dev_sysctl_table[] __read_mostly = {
	{
		.procname	= "debug",
		.data		= &s_debug,
		.maxlen		= sizeof(int),
		.mode		= 0644,
		.proc_handler	= proc_dointvec,
	},
	{
		.procname	= "enable",
		.data		= &s_enable,
		.maxlen		= sizeof(int),
		.mode		= 0644,
		.proc_handler	= proc_dointvec,
	},
};

static int __init ovnet_dev_init(void)
{
	int err, i;

	pr_info("OVNET:ovnet_dev_init...\n");
	memset(s_if_map, 0, sizeof(s_if_map));
	s_map_cnt = 0;

	rtnl_lock();
	err = __rtnl_link_register(&ovnet_link_ops);
	if (err) {
		rtnl_unlock();
		pr_info("OVNET:rtnl_link_register failed! %d\n", err);
		return -1;
	}

	for (i = 0; i < numvnets; i++) {
		struct net_device *dev;

		dev = alloc_netdev(sizeof(struct ovnet_priv), "ovnet%d",
				   NET_NAME_UNKNOWN, ovnet_setup);
		if (!dev) {
			err = -ENOMEM;
			goto err_unreg;
		}
		dev->rtnl_link_ops = &ovnet_link_ops;
		err = register_netdevice(dev);
		if (err < 0) {
			free_netdev(dev);
			goto err_unreg;
		}
	}
	rtnl_unlock();

	s_ovnet_table_header = register_net_sysctl(&init_net, "net/ovnet_dev",
						   s_ovnet_dev_sysctl_table);
	return 0;

err_unreg:
	__rtnl_link_unregister(&ovnet_link_ops);
	rtnl_unlock();
	pr_info("OVNET:init default ovnet device failed! %d\n", err);
	return -1;
}

static void __exit ovnet_dev_fini(void)
{
	rtnl_link_unregister(&ovnet_link_ops);
	if (s_ovnet_table_header)
		unregister_net_sysctl_table(s_ovnet_table_header);
	pr_info("OVNET:ovnet_dev_fini...\n");
}

module_init(ovnet_dev_init);
module_exit(ovnet_dev_fini);
MODULE_LICENSE("GPL");
MODULE_AUTHOR("Oplus (6.12 clean bridge)");
MODULE_DESCRIPTION("Oplus Virtual Network interface for ColorOS 17 on Linux 6.12");
